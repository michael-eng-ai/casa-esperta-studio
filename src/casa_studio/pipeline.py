"""Orchestrator: topic queue -> per-channel A/B videos -> script -> review -> frames -> [GATE 1: frame
approval] -> video + voice -> assembly -> [GATE 2: final approval] -> ready-to-post folder.

The studio NEVER posts to TikTok: it writes output/ready/<channel>/<video_id>/ for you to post by hand."""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import db, prompts
from .assemble import assemble, build_segment
from .compliance import caption_with_disclosure, check_script
from .config import Settings
from .gateway import BudgetExceeded, Gateway, NoProvider
from .media import generate_image, generate_tts, generate_video
from .pricing import GENERATED_KINDS, estimate_video
from .validator import build_input
from .validator import validate as decide

# video status machine
PLANNED, SCRIPTED, NEEDS_FIX = "planned", "scripted", "needs_fix"
AWAIT_FRAMES, FRAMES_OK, AWAIT_FINAL, READY, REJECTED = (
    "awaiting_frame_approval", "frames_approved", "awaiting_final_approval", "ready_to_post", "rejected")


JSON_ATTEMPTS = 2  # one retry: small free models miss the format now and then, a third miss is a pattern


class InvalidReply(ValueError):
    """The model answered, but not with the single JSON object every agent prompt asks for."""


def parse_json(text: str) -> dict:
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1:
        raise InvalidReply("resposta do modelo sem JSON")
    try:
        return json.loads(text[start : end + 1])
    except json.JSONDecodeError as e:
        raise InvalidReply(f"resposta do modelo com JSON invalido ({e.msg})") from e


def is_json_object(text: str) -> bool:
    try:
        parse_json(text)
    except InvalidReply:
        return False
    return True


@dataclass
class Studio:
    s: Settings
    con: sqlite3.Connection
    gw: Gateway
    log: list[str] = field(default_factory=list)

    def say(self, msg: str) -> None:
        self.log.append(msg)

    def ask_json(self, agent: str, system: str, user: str, **routing) -> dict:
        """Every agent must answer with one JSON object. A malformed reply is asked again instead of
        being cached, and after JSON_ATTEMPTS the caller decides what to skip."""
        problem = ""
        for _ in range(JSON_ATTEMPTS):
            reply = self.gw.complete(agent, system, user, accept=is_json_object, **routing)
            try:
                return parse_json(reply)
            except InvalidReply as e:
                problem = str(e)
        raise InvalidReply(f"{agent}: {JSON_ATTEMPTS} tentativas sem JSON valido ({problem})")

    # ------------------------------------------------------------------ plan
    def plan(self, n: int = 1, pillar: str | None = None, new: bool = False) -> list[str]:
        """Take n topics (seed first, then Garimpo LLM) and create 1 video per active channel for each."""
        topics: list[int] = []
        if not new:
            for t in self.s.topics_seed:
                if len(topics) >= n:
                    break
                if pillar and t["pillar"] != pillar:
                    continue
                exists = db.one(self.con, "SELECT id FROM topics WHERE title=?", (t["title"],))
                if exists:
                    continue
                cur = self.con.execute(
                    "INSERT INTO topics(title,pillar,future_product,status,source,created_ts) VALUES (?,?,?,?,?,?)",
                    (t["title"], t["pillar"], t.get("future_product"), "queued", "seed", _ts()))
                topics.append(cur.lastrowid)
        if len(topics) < n:
            pil = pillar or self.s.pillars[len(topics) % len(self.s.pillars)]
            used = [r["title"] for r in db.rows(self.con, "SELECT title FROM topics")]
            reply = self.ask_json("garimpo", prompts.GARIMPO,
                                  f"PILAR: {pil}\nQUANTIDADE: {n - len(topics)}\nJA USADOS: {used[-30:]}")
            for t in reply.get("topics", [])[: n - len(topics)]:
                cur = self.con.execute(
                    "INSERT OR IGNORE INTO topics(title,pillar,future_product,angle,status,source,created_ts)"
                    " VALUES (?,?,?,?,?,?,?)",
                    (t["title"], t.get("pillar", pil), t.get("future_product"), t.get("angle"), "queued", "garimpo", _ts()))
                if cur.rowcount:  # an ignored duplicate leaves lastrowid at the connection's previous insert
                    topics.append(cur.lastrowid)
                else:
                    self.say(f"tema '{t['title']}' ja estava na fila; ignorado")
        vids = []
        for tid in topics:
            for ch in self.s.active_channels:
                vid = f"v{tid:03d}-{ch}"
                self.con.execute("INSERT OR IGNORE INTO videos(id,topic_id,channel,status,created_ts,updated_ts)"
                                 " VALUES (?,?,?,?,?,?)", (vid, tid, ch, PLANNED, _ts(), _ts()))
                vids.append(vid)
        self.con.commit()
        self.say(f"{len(topics)} tema(s) na fila -> {len(vids)} video(s) (1 por canal ativo, teste A/B).")
        return vids

    # ------------------------------------------------------------------ helpers
    def video(self, vid: str) -> dict:
        v = db.rows(self.con, "SELECT v.*, t.title, t.pillar, t.future_product FROM videos v "
                              "JOIN topics t ON t.id=v.topic_id WHERE v.id=?", (vid,))
        if not v:
            raise KeyError(f"video {vid} nao existe")
        return v[0]

    def _set(self, vid: str, **cols) -> None:
        cols["updated_ts"] = _ts()
        sets = ",".join(f"{k}=?" for k in cols)
        self.con.execute(f"UPDATE videos SET {sets} WHERE id=?", (*cols.values(), vid))
        self.con.commit()

    def vdir(self, vid: str) -> Path:
        d = self.s.output_dir / "videos" / vid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def queue(self, channel: str | None, statuses: tuple[str, ...], limit: int | None) -> list[dict]:
        sql = f"SELECT id FROM videos WHERE status IN ({','.join('?' * len(statuses))})"
        params: list = list(statuses)
        if channel:
            sql += " AND channel=?"
            params.append(channel)
        sql += " ORDER BY topic_id, channel"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return [self.video(r["id"]) for r in db.rows(self.con, sql, tuple(params))]

    # ------------------------------------------------------------------ preflight
    def preflight(self, channel: str | None = None, limit: int | None = None) -> dict:
        vids = self.queue(channel, (PLANNED, SCRIPTED, NEEDS_FIX, FRAMES_OK), limit)
        per = [dict(estimate_video(self.s, v["channel"], self.gw), video_id=v["id"], status=v["status"]) for v in vids]
        total = round(sum(p["total_usd"] for p in per), 4)
        remaining = {}
        for ch in {p["channel"] for p in per}:
            lims = self.gw.limits(ch, None)
            remaining[ch] = {f"{sc}:{k}:{per_}": round(cap - self.gw.burn(sc, k, per_), 4)
                             for sc, k, per_, cap in lims}
        return {"videos": per, "total_usd": total, "total_brl": round(total * self.s.fx, 2), "remaining_usd": remaining}

    # ------------------------------------------------------------------ produce
    def produce(self, channel: str | None = None, limit: int | None = None) -> list[str]:
        """Advance every eligible video until it hits a human gate. Returns touched video ids."""
        touched, capped = [], set()
        for v in self.queue(channel, (PLANNED, NEEDS_FIX, SCRIPTED, FRAMES_OK), limit):
            if v["channel"] in capped:
                continue
            try:
                if v["status"] in (PLANNED, NEEDS_FIX):
                    self.write_script(v)
                    v = self.video(v["id"])
                if v["status"] == SCRIPTED:
                    self.make_frames(v)
                elif v["status"] == FRAMES_OK:
                    self.make_video(v)
                touched.append(v["id"])
            except BudgetExceeded as e:
                self.say(f"{v['id']}: {e}")
                if " de channel " in str(e):
                    capped.add(v["channel"])  # this channel stops; the other channels keep their own budgets
                else:
                    break  # global or agent cap: stop the whole batch
            except NoProvider as e:
                self.say(f"{v['id']}: {e}")
            except InvalidReply as e:
                self.say(f"{v['id']}: {e}; o video fica na fila para a proxima rodada")
        return touched

    def write_script(self, v: dict) -> None:
        ch = self.s.channels[v["channel"]]
        n_shots = len(ch["shots"])
        user = (f"TEMA: {v['title']}\nPILAR: {v['pillar']}\nPRODUTO_FUTURO: {v['future_product']}\n"
                f"CANAL: {v['channel']}\nESTILO: {ch['style']}\nMODELO_DE_ROTEIRO:\n{ch['script_template']}\n"
                f"GANCHOS_DO_CANAL: {ch.get('hook_bank')}\nCORTES: {n_shots}\nFASE: {self.s.phase}")
        previous = self._previous_failures(v)
        if previous:
            # a needs_fix video is rewritten WITH the reasons it failed; without them the prompt is identical,
            # the LLM cache returns the same script and it fails the same way forever
            user += f"\nTENTATIVA_ANTERIOR_REPROVADA (corrija isto desde o rascunho): {previous}"
        draft = self.ask_json("lina", prompts.LINA, user, channel=v["channel"], video_id=v["id"], tier="draft")
        writer_family = self.gw.last.get("family")
        issues = check_script(draft, self.s.phase)
        writer_key = self.gw.last.get("key")
        try:
            review = self.ask_json(
                "revisor", prompts.REVISOR,
                f"CANAL: {v['channel']}\nESTILO: {ch['style']}\nROTEIRO:\n{json.dumps(draft, ensure_ascii=False)}\n"
                f"PROBLEMAS_AUTOMATICOS: {issues}", channel=v["channel"], video_id=v["id"], tier="review",
                exclude_families={writer_family} if writer_family else None)
            review["_reviewer"] = self.gw.last.get("key")
        except NoProvider as e:
            # never review with the writer's own manufacturer: skip it, say why, and let Decision 1 still check
            reason = f"revisao pulada: nenhum revisor de outro fabricante disponivel ({e})"
            self.gw.record(kind="llm", agent="revisor", channel=v["channel"], video_id=v["id"], tier="review",
                           route="text_review", status="skipped", cost_usd=0.0,
                           note=reason[:300])
            self.say(f"{v['id']}: {reason[:200]}")
            review = {"verdict": "skipped", "issues": [], "skipped_reason": reason, "_reviewer": None}
        review["_writer"] = writer_key
        review["_writer_family"] = writer_family
        # final polish with the stronger model only now (routing policy), using reviewer + rule feedback
        final_user = (user + f"\nRASCUNHO:\n{json.dumps(draft, ensure_ascii=False)}\n"
                      f"REVISAO: {json.dumps(review, ensure_ascii=False)}\nREGRAS_VIOLADAS: {issues}\n"
                      "Entregue a versao final corrigida.")
        final = self.ask_json("lina", prompts.LINA, final_user, channel=v["channel"], video_id=v["id"], tier="final")
        final_family = self.gw.last.get("family")
        final_issues = check_script(final, self.s.phase)
        # VALIDADOR (Gemini Decision 1): typed checks; below threshold -> automatic rework, then needs_fix
        verdicts = []
        verdict = decide(self.gw, "script", build_input("script", v["channel"], ch, final),
                         channel=v["channel"], video_id=v["id"], writer_family=final_family)
        verdicts.append(verdict.as_dict())
        reworks = 0
        while not verdict.ok and not verdict.unavailable and reworks < int(self.s.agents.get("validador", {}).get("max_rework", 1)):
            reworks += 1
            self.say(f"{v['id']}: validador reprovou ({', '.join(verdict.failed)}) -> retrabalho {reworks}")
            final = parse_json(self.gw.complete(
                "lina", prompts.LINA, user + f"\nROTEIRO_ATUAL:\n{json.dumps(final, ensure_ascii=False)}\n"
                f"VALIDACAO_REPROVADA: {verdict.feedback()}\nCorrija exatamente esses pontos e entregue o roteiro final.",
                channel=v["channel"], video_id=v["id"], tier="final"))
            final_family = self.gw.last.get("family")
            final_issues = check_script(final, self.s.phase)
            verdict = decide(self.gw, "script", build_input("script", v["channel"], ch, final),
                             channel=v["channel"], video_id=v["id"], writer_family=final_family)
            verdicts.append(verdict.as_dict())
        problems = final_issues + [f"validador: {k}" for k in verdict.failed]
        status = NEEDS_FIX if problems else SCRIPTED
        self._set(v["id"], script_json=db.jdump(final), status=status,
                  review_json=db.jdump({"reviewer": review, "rule_issues_draft": issues, "rule_issues_final": final_issues,
                                        "validation": verdicts, "writer_family": final_family}),
                  post_title=final.get("caption", v["title"])[:120])
        self.say(f"{v['id']}: roteiro {'com problemas: ' + '; '.join(problems) if problems else 'ok'}")

    @staticmethod
    def _writer_family(v: dict) -> str | None:
        review = db.jload(v.get("review_json"), {}) or {}
        return review.get("writer_family") or (review.get("reviewer") or {}).get("_writer_family")

    def _previous_failures(self, v: dict) -> str:
        if v.get("status") != NEEDS_FIX:
            return ""
        review = db.jload(v.get("review_json"), {}) or {}
        parts = list(review.get("rule_issues_final") or [])
        vals = review.get("validation") or []
        if vals:
            last = vals[-1]
            parts += [f"{k}: {c.get('instructions')} (nota {c.get('value')}, minimo {c.get('threshold')})"
                      for k, c in (last.get("checks") or {}).items() if not c.get("passed")]
        if v.get("notes"):
            parts.append(str(v["notes"]))
        return "; ".join(parts)[:1500]

    def make_frames(self, v: dict) -> None:
        ch = self.s.channels[v["channel"]]
        script = db.jload(v["script_json"], {})
        shots = ch["shots"]
        reply = self.ask_json(
            "visual", prompts.VISUAL,
            f"TEMA: {v['title']}\nPILAR: {v['pillar']}\nCANAL: {v['channel']}\nESTILO: {ch['style']}\n"
            f"CORTES: {len(shots)}\nTIPOS: {[s['kind'] for s in shots]}\nROTEIRO: {json.dumps(script, ensure_ascii=False)}",
            channel=v["channel"], video_id=v["id"])
        prompts_by_shot = {int(f.get("shot", i)): f["prompt"] for i, f in enumerate(reply.get("frames", []))}
        d = self.vdir(v["id"]) / "frames"
        d.mkdir(exist_ok=True)
        frames = []
        for i, shot in enumerate(shots):
            if shot["kind"] not in GENERATED_KINDS:
                frames.append({"shot": i, "kind": shot["kind"], "file": None, "prompt": None})
                continue
            prompt = prompts_by_shot.get(i, f"{v['title']}, cena {i + 1}, 9:16")
            out = d / f"shot{i:02d}.png"
            generate_image(self.gw, v["channel"], ch["routes"]["image"], prompt, out, v["id"],
                           label=f"{v['channel']} corte {i + 1} ({shot['kind']})", topic_id=v["topic_id"],
                           pillar=v["pillar"], shot=i)
            frames.append({"shot": i, "kind": shot["kind"], "file": str(out), "prompt": prompt})
        self._set(v["id"], frames_json=db.jdump(frames), status=AWAIT_FRAMES)
        self.say(f"{v['id']}: quadros prontos em {d} -> aprove com: studio approve {v['id']} --gate frames")

    def make_video(self, v: dict) -> None:
        final, progress = self._render(v, self.vdir(v["id"]) / "final.mp4")
        files = {"final": str(final), "shots": progress}
        self._set(v["id"], files_json=db.jdump(files), status=AWAIT_FINAL)
        self.say(f"{v['id']}: video pronto {final} -> aprove com: studio approve {v['id']} --gate final")

    def preview(self, vid: str) -> dict:
        """TEST-ONLY render while the video still waits for YOUR frame approval. It does not approve anything,
        does not change the status and records no approval: it assembles preview_NAO_APROVADO.mp4 and runs the
        validator's 'final' checks so you can watch the result before deciding. Paid media still goes through
        the gateway (use STUDIO_NO_PAID_MEDIA=1 to keep it at stills + ken-burns + free TTS)."""
        v = self.video(vid)
        if v["status"] != AWAIT_FRAMES:
            raise ValueError(f"{vid} esta em '{v['status']}'; preview e so para videos aguardando aprovacao dos quadros")
        out, progress = self._render(v, self.vdir(vid) / "preview_NAO_APROVADO.mp4")
        ch = self.s.channels[v["channel"]]
        script = db.jload(v["script_json"], {})
        verdict = decide(self.gw, "final", build_input("final", v["channel"], ch, script,
                                                       caption_with_disclosure(script, ch["ai_label"])),
                         channel=v["channel"], video_id=vid, writer_family=self._writer_family(v))
        review = db.jload(v["review_json"], {})
        review["preview_validation"] = verdict.as_dict()
        self._set(vid, review_json=db.jdump(review), files_json=db.jdump({"preview": str(out), "shots": progress}))
        self.say(f"{vid}: PREVIEW (nao aprovado) em {out}; status continua '{AWAIT_FRAMES}'")
        return {"file": str(out), "validation": verdict.as_dict()}

    def _render(self, v: dict, out: Path) -> tuple[Path, dict]:
        ch = self.s.channels[v["channel"]]
        script = db.jload(v["script_json"], {})
        frames = db.jload(v["frames_json"], [])
        beats = script.get("beats", [])
        d = self.vdir(v["id"])
        tmp = Path(tempfile.mkdtemp(prefix="seg_"))
        segs = []
        vroutes = ch["routes"]["video"]
        tts_route = ch["routes"].get("tts") if ch.get("voice") == "tts" else None
        # Per-shot progress is saved as soon as a clip or voice-over exists, so a run that dies later
        # (ffmpeg error, budget block, Ctrl+C) resumes from here instead of paying for them again.
        progress: dict[str, dict] = (db.jload(v["files_json"], {}) or {}).get("shots", {})
        for i, shot in enumerate(ch["shots"]):
            beat = beats[min(i, len(beats) - 1)] if beats else {}
            clip, native = None, False
            fr = frames[i] if i < len(frames) else {}
            done = progress.get(str(i), {})
            if fr.get("file"):
                frame_stamp = Path(fr["file"]).stat().st_mtime_ns
                clip = _existing(done.get("clip")) if done.get("frame_stamp") == frame_stamp else None
                native = bool(done.get("native")) if clip else False
                if clip is None:
                    route = vroutes.get(shot["kind"]) or vroutes["default"]
                    clip, native = generate_video(self.gw, v["channel"], route, Path(fr["file"]), fr["prompt"],
                                                  float(shot["seconds"]), d / f"clip{i:02d}.mp4", v["id"], variant=i)
                    done = {"clip": str(clip), "native": native, "frame_stamp": frame_stamp}
                    self._save_shot(v["id"], progress, i, done)
            voice = None
            if beat.get("line") and tts_route and not native:
                voice = _existing(done.get("voice")) if done.get("line") == beat["line"] else None
                if voice is None:
                    voice = generate_tts(self.gw, v["channel"], tts_route, beat["line"], d / f"vo{i:02d}.wav", v["id"])
                    done = {**done, "voice": str(voice), "line": beat["line"]}
                    self._save_shot(v["id"], progress, i, done)
            segs.append(build_segment(shot, beat, clip, voice, tmp / f"seg{i:02d}.mp4", tmp, native_audio=native))
        return assemble(segs, ch["ai_label"], out), progress

    def _save_shot(self, vid: str, progress: dict[str, dict], shot: int, done: dict) -> None:
        progress[str(shot)] = done
        self._set(vid, files_json=db.jdump({"shots": progress}))

    # ------------------------------------------------------------------ approvals
    def approve(self, vid: str, gate: str, approve: bool = True, note: str = "", force: bool = False) -> str:
        v = self.video(vid)
        expected = {"frames": AWAIT_FRAMES, "final": AWAIT_FINAL}[gate]
        if v["status"] != expected:
            raise ValueError(f"{vid} esta em '{v['status']}', nao em '{expected}'")
        if gate == "final" and approve and not force:
            ch = self.s.channels[v["channel"]]
            script = db.jload(v["script_json"], {})
            verdict = decide(self.gw, "final", build_input("final", v["channel"], ch, script,
                                                           caption_with_disclosure(script, ch["ai_label"])),
                             channel=v["channel"], video_id=vid, writer_family=self._writer_family(v))
            review = db.jload(v["review_json"], {})
            review.setdefault("validation", []).append(verdict.as_dict())
            self._set(vid, review_json=db.jdump(review))
            if not verdict.ok:
                msg = f"validador reprovou antes da aprovacao final: {verdict.feedback()}"
                self.con.execute("INSERT INTO approvals(video_id,gate,decision,note,ts) VALUES (?,?,?,?,?)",
                                 (vid, gate, "blocked_by_validator", msg[:500], _ts()))
                self._set(vid, status=NEEDS_FIX, notes=msg[:500])
                self.say(f"{vid}: {msg} -> volta para retrabalho (use --force para aprovar mesmo assim)")
                return NEEDS_FIX
        self.con.execute("INSERT INTO approvals(video_id,gate,decision,note,ts) VALUES (?,?,?,?,?)",
                         (vid, gate, "approved" if approve else "rejected", note, _ts()))
        if gate == "frames":
            # rejected frames go back to SCRIPTED: next `produce` regenerates them (costs again)
            self._set(vid, status=FRAMES_OK if approve else SCRIPTED, notes=note)
            return FRAMES_OK if approve else SCRIPTED
        if not approve:
            self._set(vid, status=REJECTED, notes=note)
            return REJECTED
        self.export_ready(self.video(vid))
        return READY

    def export_ready(self, v: dict) -> Path:
        ch = self.s.channels[v["channel"]]
        script = db.jload(v["script_json"], {})
        files = db.jload(v["files_json"], {})
        out = self.s.output_dir / "ready" / v["channel"] / v["id"]
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy(files["final"], out / "video.mp4")
        (out / "caption.txt").write_text(caption_with_disclosure(script, ch["ai_label"]), encoding="utf-8")
        (out / "checklist.md").write_text(CHECKLIST.format(handle=ch.get("handle", v["channel"]), vid=v["id"],
                                                           title=v["title"]), encoding="utf-8")
        self._set(v["id"], status=READY)
        self.say(f"{v['id']}: pronto para postar em {out}")
        return out


CHECKLIST = """# Checklist antes de postar ({vid}) na conta {handle}

Tema: {title}

O estudio NAO posta sozinho. Poste pelo app do TikTok e marque cada item:

- [ ] Ativei o rotulo "Conteudo gerado por IA" do TikTok (Mais opcoes > Rotulo de conteudo de IA)
- [ ] O selo de IA aparece na tela desde o 1o segundo
- [ ] O produto mostrado e o produto real (mesmo tamanho, cor, funcoes); nada de produto inventado por IA
- [ ] Sem depoimento/unboxing inventado, sem escassez ou numero de vendas falso, sem promessa de saude
- [ ] Nenhuma bebida alcoolica aparece (drink sem alcool)
- [ ] Musica escolhida da Biblioteca de Musica Comercial do TikTok, baixa, por baixo da voz
- [ ] Fase 1: sem link de produto; CTA "segue pra parte 2" / "salva pra lembrar"
- [ ] Postei na conta certa ({handle}) e anotei o titulo para casar com a exportacao do TikTok Studio
"""


def _existing(path: str | None) -> Path | None:
    """A recorded artifact is only reusable while its file is still on disk and not empty."""
    if not path:
        return None
    found = Path(path)
    return found if found.is_file() and found.stat().st_size > 0 else None


def _ts() -> str:
    return db.now().isoformat(timespec="seconds")

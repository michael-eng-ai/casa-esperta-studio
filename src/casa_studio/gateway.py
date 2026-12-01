"""THE single choke point for every LLM and media call, with free-tier-first provider routing.

For each call: take the route's candidates (config/providers.yaml) -> order them local > free > cheapest paid
-> skip candidates with no key in .env, in cooldown after a 429, or whose FREE quota (rpm/rpd/tpm/tpd/units
per day, counted from our own ledger) is used up -> estimate cost -> check budgets (global / channel / agent,
day / month; soft alert at 80%, hard block above the cap) -> call -> on 429 put the candidate in cooldown and
fall back to the next one -> record everything (free calls too, with tokens and the shadow cost they would have
had at the paid price) in the SQLite ledger.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import db
from .config import Settings


class BudgetExceeded(RuntimeError):
    pass


class RateLimited(RuntimeError):
    """Provider said 429 / quota exhausted. per_day=True means wait for the daily reset."""

    def __init__(self, msg: str, per_day: bool = False, overloaded: bool = False):
        super().__init__(msg)
        self.per_day = per_day
        self.overloaded = overloaded  # 503 "high demand": longer cooldown (policy.cooldown_s_on_503)


class Unavailable(RuntimeError):
    """Candidate cannot serve this request (no stills on disk, optional package missing, auth error...).
    usage (tokens_in/tokens_out) is set when the provider already billed the call (e.g. empty MAX_TOKENS reply)."""

    def __init__(self, msg: str, usage: dict | None = None):
        super().__init__(msg)
        self.usage = usage


class NoProvider(RuntimeError):
    pass


Responder = Callable[[str, str, str], str]  # (agent, system, user) -> text  (mock/tests)
BILLING_RANK = {"local": 0, "free": 0, "paid": 1}  # free and local keep the order written in the route


# "per day" in any spelling (per_day, PerDay, per-day), the RPD/TPD acronyms as whole words, or "daily".
_DAILY_MARKERS = re.compile(r"per[\s_-]*day|\b(rpd|tpd|daily)\b", re.IGNORECASE)


def is_daily_limit(msg: str) -> bool:
    """Only an explicit daily marker means "wait for the reset". Anything else gets the short cooldown:
    guessing "daily" for a per-minute 429 drops a free tier for the rest of the day, while the opposite
    mistake only costs one more free 429 a minute later."""
    return bool(_DAILY_MARKERS.search(msg))


class Gateway:
    def __init__(self, settings: Settings, con: sqlite3.Connection, responder: Responder | None = None):
        self.s = settings
        self.con = con
        self.responder = responder
        if responder is None and settings.mock:
            from .mock_llm import mock_responder

            self.responder = mock_responder
        self.messages: list[str] = []
        self.decision_responder = None  # tests: callable(questions) -> answers (Decisions API format)
        self.decision_fallback_responder = None  # tests: callable(questions) -> Claude-style JSON reply
        self.last: dict = {}          # last candidate used (key, family, billing) - pipeline uses it for cross review
        if not settings.mock and responder is None:
            install_litellm_callback(self)

    # ================================================================== budgets
    def _spent(self, period_col: str, period: str, col: str | None = None, key: str | None = None) -> float:
        sql = f"SELECT COALESCE(SUM(cost_usd),0) FROM ledger WHERE {period_col}=? AND status IN ('ok','downgraded')"
        params: list = [period]
        if col:
            sql += f" AND {col}=?"
            params.append(key)
        return float(db.one(self.con, sql, tuple(params)) or 0.0)

    def limits(self, channel: str | None, agent: str | None) -> list[tuple[str, str, str, float]]:
        out = []
        g = self.s.budgets.get("global", {})
        for per in ("daily", "monthly"):
            if g.get(f"{per}_usd") is not None:
                out.append(("global", "*", per, float(g[f"{per}_usd"])))
        if channel and channel in self.s.channels:
            b = self.s.channels[channel].get("budget", {})
            for per in ("daily", "monthly"):
                if b.get(f"{per}_usd") is not None:
                    out.append(("channel", channel, per, float(b[f"{per}_usd"])))
        if agent and agent in self.s.agents:
            b = self.s.agents[agent].get("budget", {})
            for per in ("daily", "monthly"):
                if b.get(f"{per}_usd") is not None:
                    out.append(("agent", agent, per, float(b[f"{per}_usd"])))
        return out

    def burn(self, scope: str, key: str, per: str) -> float:
        t = db.now()
        period_col, period = ("day", t.strftime("%Y-%m-%d")) if per == "daily" else ("month", t.strftime("%Y-%m"))
        col = {"global": None, "channel": "channel", "agent": "agent"}[scope]
        return self._spent(period_col, period, col, key if col else None)

    def check(self, est: float, channel: str | None, agent: str | None) -> None:
        settings = self.s.budgets.get("settings", {})
        soft = float(settings.get("soft_alert_ratio", 0.8))
        t = db.now()
        for scope, key, per, cap in self.limits(channel, agent):
            spent = self.burn(scope, key, per)
            period = t.strftime("%Y-%m-%d") if per == "daily" else t.strftime("%Y-%m")
            if est > 0 and (cap <= 0 or spent + est > cap):
                if settings.get("hard_block", True):
                    msg = (f"BLOQUEADO: limite {per} de {scope} '{key}' = US${cap:.2f}; gasto US${spent:.4f} "
                           f"+ estimativa US${est:.4f} passaria do teto.")
                    self._alert(scope, key, period, "hard", (spent + est) / cap if cap else 1.0, msg)
                    raise BudgetExceeded(msg)
            elif cap > 0 and est > 0 and spent + est >= soft * cap:
                ratio = (spent + est) / cap
                self._alert(scope, key, period, "soft", ratio,
                            f"ALERTA: {scope} '{key}' em {ratio:.0%} do limite {per} (US${cap:.2f}).")

    def _alert(self, scope, key, period, level, ratio, msg):
        self.messages.append(msg)
        self.con.execute(
            "INSERT OR IGNORE INTO alerts(ts,scope,key,period,level,ratio,message) VALUES (?,?,?,?,?,?,?)",
            (db.now().isoformat(timespec="seconds"), scope, key, period, level, ratio, msg))
        self.con.commit()

    def channel_burn_ratio(self, channel: str | None) -> float:
        if not channel or channel not in self.s.channels:
            return 0.0
        ratios = [self.burn(sc, k, per) / cap for sc, k, per, cap in self.limits(channel, None)
                  if sc == "channel" and cap > 0]
        return max(ratios, default=0.0)

    # ================================================================== routing
    def billing(self, cand: dict) -> str:
        b = str(cand.get("billing") or "paid").strip().lower()
        return b if b in BILLING_RANK else "paid"

    def has_keys(self, cand: dict) -> bool:
        if self.s.mock:
            return True  # mock mode simulates every provider (no network)
        return all(os.environ.get(k) for k in cand.get("env", []))

    def unit_price(self, cand: dict) -> float:
        p = cand.get("paid", {})
        return float(p.get("usd", 0.0))

    def llm_price(self, cand: dict, tin: int, tout: int) -> float:
        p = cand.get("paid", {})
        return (tin * float(p.get("in", 0)) + tout * float(p.get("out", 0))) / 1_000_000

    def ordered(self, route: str) -> list[dict]:
        cands = self.s.route(route)
        policy = self.s.providers.get("policy", {})
        if policy.get("order", "free_first") != "free_first" or route in policy.get("keep_order", []):
            return cands

        def price(c):
            if c["kind"] == "llm":
                return self.llm_price(c, 1500, 700)
            return self.unit_price(c)

        return sorted(cands, key=lambda c: (2 if c.get("last_resort") else BILLING_RANK[self.billing(c)],
                                            price(c) if self.billing(c) == "paid" else 0))

    def _reset_start(self, cand: dict) -> datetime:
        tz = ZoneInfo((cand.get("free") or {}).get("reset", "UTC"))
        now = datetime.now(tz)
        return now.replace(hour=0, minute=0, second=0, microsecond=0)

    def _next_reset(self, cand: dict) -> datetime:
        return self._reset_start(cand) + timedelta(days=1)

    def quota_usage(self, cand: dict) -> dict:
        """Free-tier consumption counted from our ledger (ok calls on this candidate)."""
        since_day = self._reset_start(cand).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
        since_min = (db.now() - timedelta(seconds=60)).isoformat(timespec="seconds")
        q = ("SELECT COUNT(*), COALESCE(SUM(tokens_in+tokens_out),0), COALESCE(SUM(units),0) FROM ledger "
             "WHERE candidate=? AND status IN ('ok','downgraded') AND ts>=?")
        d = self.con.execute(q, (cand["key"], since_day)).fetchone()
        m = self.con.execute(q, (cand["key"], since_min)).fetchone()
        return {"rpd": d[0], "tpd": d[1], "units_day": d[2], "rpm": m[0], "tpm": m[1]}

    def quota_ok(self, cand: dict, est_tokens: int = 0, units: float = 1) -> tuple[bool, str]:
        if self.billing(cand) != "free":
            return True, ""
        lim = cand.get("free") or {}
        u = self.quota_usage(cand)
        checks = [("rpm", u["rpm"] + 1), ("rpd", u["rpd"] + 1), ("tpm", u["tpm"] + est_tokens),
                  ("tpd", u["tpd"] + est_tokens), ("units_per_day", u["units_day"] + units)]
        for name, value in checks:
            if lim.get(name) is not None and value > float(lim[name]):
                return False, f"cota gratis {name} ({lim[name]}) esgotada"
        return True, ""

    def cooling(self, cand: dict) -> bool:
        r = self.con.execute("SELECT until_ts FROM cooldowns WHERE candidate=?", (cand["key"],)).fetchone()
        return bool(r and r[0] > db.now().isoformat(timespec="seconds"))

    def cooldown(self, cand: dict, per_day: bool, reason: str, overloaded: bool = False) -> None:
        if overloaded and not per_day:
            until = db.now() + timedelta(seconds=int(self.s.providers.get("policy", {}).get("cooldown_s_on_503", 300)))
        elif per_day:
            until = self._next_reset(cand).astimezone().replace(tzinfo=None)
        else:
            until = db.now() + timedelta(seconds=int(self.s.providers.get("policy", {}).get("cooldown_s_on_429", 65)))
        self.con.execute("INSERT OR REPLACE INTO cooldowns VALUES (?,?,?)",
                         (cand["key"], until.isoformat(timespec="seconds"), reason[:200]))
        self.con.commit()

    def candidates(self, route: str, exclude_families: set[str] | None = None, est_tokens: int = 0,
                   units: float = 1) -> list[tuple[dict, str]]:
        """Ordered (candidate, skip_reason) list; skip_reason == '' means usable now."""
        out = []
        free_only = os.environ.get("STUDIO_FREE_ONLY", "").lower() in ("1", "true", "yes")
        no_paid_media = os.environ.get("STUDIO_NO_PAID_MEDIA", "").lower() in ("1", "true", "yes")
        for c in self.ordered(route):
            reason = ""
            if free_only and self.billing(c) == "paid":
                reason = "STUDIO_FREE_ONLY=1 (so gratis/local)"
            elif no_paid_media and c["kind"] in ("image", "video", "tts") and self.billing(c) == "paid":
                reason = "STUDIO_NO_PAID_MEDIA=1 (imagem/video/voz so gratis/local)"
            elif not self.has_keys(c):
                reason = "sem chave no .env (" + ", ".join(c.get("env", [])) + ")"
            elif exclude_families and c.get("family") in exclude_families:
                reason = f"mesmo fabricante do autor ({c.get('family')})"
            elif self.cooling(c):
                reason = "em resfriamento apos 429"
            else:
                ok, why = self.quota_ok(c, est_tokens, units)
                reason = "" if ok else why
            out.append((c, reason))
        return out

    # ================================================================== ledger
    def record(self, **kw) -> None:
        t = db.now()
        cols = dict(ts=t.isoformat(timespec="seconds"), day=t.strftime("%Y-%m-%d"), month=t.strftime("%Y-%m"),
                    mock=int(self.s.mock))
        cols.update(kw)
        keys = ",".join(cols)
        self.con.execute(f"INSERT INTO ledger({keys}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))
        self.con.commit()

    def _route_call(self, kind: str, route: str, *, agent: str, channel: str | None, video_id: str | None,
                    tier: str | None, est_tokens: int, units: float, est_cost_fn, run_fn,
                    exclude_families: set[str] | None = None):
        """Generic routed call. run_fn(cand) -> (result, usage_dict). Returns result."""
        errors = []
        budget_error: BudgetExceeded | None = None
        for cand, skip in self.candidates(route, exclude_families, est_tokens, units):
            if skip:
                errors.append(f"{cand['key']}: {skip}")
                continue
            billing = self.billing(cand)
            paid_est = est_cost_fn(cand)
            est = paid_est if billing == "paid" else 0.0
            base = dict(kind=kind, channel=channel, agent=agent, provider=cand.get("family"),
                        model=cand.get("model", cand["key"]), tier=tier, video_id=video_id, billing=billing,
                        candidate=cand["key"], route=route)
            try:
                self.check(est, channel, agent)
            except BudgetExceeded as e:
                # paid candidate over the cap: log the block and still try the remaining (free) candidates
                self.record(**base, status="blocked", cost_usd=0.0, note=str(e)[:300])
                budget_error = e
                errors.append(f"{cand['key']}: bloqueado pelo orcamento")
                continue
            try:
                result, usage = run_fn(cand)
            except RateLimited as e:
                self.cooldown(cand, e.per_day, str(e), overloaded=getattr(e, "overloaded", False))
                self.record(**base, status="rate_limited", cost_usd=0.0, note=str(e)[:300])
                self.messages.append(f"{cand['key']}: limite do provedor (429) -> tentando o proximo")
                errors.append(f"{cand['key']}: 429 ({str(e)[:160]})")
                continue
            except Unavailable as e:
                if e.usage and kind in ("llm", "decision", "decision_fallback"):  # the provider billed it even though it is unusable
                    paid = self.llm_price(cand, e.usage.get("tokens_in", 0), e.usage.get("tokens_out", 0))
                    self.record(**base, status="failed", tokens_in=e.usage.get("tokens_in", 0),
                                tokens_out=e.usage.get("tokens_out", 0), cost_usd=paid if billing == "paid" else 0.0,
                                shadow_usd=paid, price_source="prices.yaml", note=str(e)[:300])
                errors.append(f"{cand['key']}: {e}")
                continue
            if kind in ("llm", "decision", "decision_fallback"):
                paid_cost = self.llm_price(cand, usage.get("tokens_in", 0), usage.get("tokens_out", 0))
            else:
                paid_cost = usage.get("units", units) * self.unit_price(cand)
            cost = paid_cost if billing == "paid" else 0.0
            if usage.get("cost_usd") is not None and billing == "paid":
                cost = float(usage["cost_usd"])
            self.record(**base, status=usage.get("status", "ok"), tokens_in=usage.get("tokens_in", 0),
                        tokens_out=usage.get("tokens_out", 0), units=usage.get("units", units), cost_usd=cost,
                        shadow_usd=paid_cost, price_source=("mock:" if self.s.mock else "") + "prices.yaml",
                        note=usage.get("note"),
                        **{k: usage[k] for k in ("calibrated", "independent") if k in usage})
            self.last = {"key": cand["key"], "family": cand.get("family"), "billing": billing, "candidate": cand}
            return result
        if budget_error is not None:
            raise budget_error
        raise NoProvider(f"nenhum provedor disponivel na rota '{route}': " + "; ".join(errors))

    # ================================================================== LLM
    def route_for(self, agent: str, tier: str, channel: str | None) -> tuple[str, bool]:
        a = self.s.agents.get(agent, {})
        if tier == "final" and a.get("final_route"):
            down = float(self.s.budgets.get("settings", {}).get("downgrade_at_ratio", 0.6))
            if self.channel_burn_ratio(channel) >= down:
                return a.get("draft_route") or a.get("route"), True
            return a["final_route"], False
        if tier == "review":
            return a.get("review_route") or self.s.agents["revisor"]["route"], False
        return a.get("draft_route") or a.get("route") or "text_draft", False

    def complete(self, agent: str, system: str, user: str, *, channel: str | None = None,
                 video_id: str | None = None, tier: str = "draft", exclude_families: set[str] | None = None,
                 route: str | None = None, accept: Callable[[str], bool] | None = None) -> str:
        """accept decides whether a reply is worth keeping. A reply the caller cannot use is still paid
        for and recorded, but caching it would replay the same failure on every later run for free."""
        downgraded = False
        if route is None:
            route, downgraded = self.route_for(agent, tier, channel)
        max_tokens = int(self.s.agents.get(agent, {}).get("max_tokens", 1000))
        est_in = (len(system) + len(user)) // 4

        cache_on = self.s.budgets.get("settings", {}).get("cache_llm", True)
        key = hashlib.sha256(f"{route}\x00{system}\x00{user}".encode()).hexdigest()
        if cache_on:
            hit = self.con.execute("SELECT response, model FROM llm_cache WHERE key=?", (key,)).fetchone()
            if hit and accept is not None and not accept(hit[0]):
                self.con.execute("DELETE FROM llm_cache WHERE key=?", (key,))  # stored before replies were checked
                self.con.commit()
                hit = None
            if hit:
                self.record(kind="llm", channel=channel, agent=agent, model=hit[1], tier=tier, video_id=video_id,
                            status="cache_hit", cost_usd=0.0, price_source="cache", route=route, billing="local")
                return hit[0]

        def run(cand):
            if self.responder is not None:
                text = self.responder(agent, system, user)
                return text, {"tokens_in": est_in, "tokens_out": max(1, len(text) // 4),
                              "status": "downgraded" if downgraded else "ok"}
            mt = max(max_tokens, int(cand.get("min_output_tokens", 0)))
            text, tin, tout = self._litellm(cand["model"], system, user, mt)
            return text, {"tokens_in": tin, "tokens_out": tout, "status": "downgraded" if downgraded else "ok"}

        text = self._route_call("llm", route, agent=agent, channel=channel, video_id=video_id, tier=tier,
                                est_tokens=est_in + max_tokens, units=0,
                                est_cost_fn=lambda c: self.llm_price(c, est_in, max_tokens), run_fn=run,
                                exclude_families=exclude_families)
        if accept is not None and not accept(text):
            return text
        self.con.execute("INSERT OR REPLACE INTO llm_cache VALUES (?,?,?,?,?,?)",
                         (key, self.last.get("candidate", {}).get("model"), text, 0, 0,
                          db.now().isoformat(timespec="seconds")))
        self.con.commit()
        return text

    def _litellm(self, model: str, system: str, user: str, max_tokens: int):
        """One retry with a bigger output budget when the reply was cut by max_tokens (truncated JSON is useless).
        Both calls are billed, so the token counts are summed."""
        text, tin, tout, finish = self._litellm_once(model, system, user, max_tokens)
        if finish == "length" and max_tokens < 8192:
            text2, tin2, tout2, _ = self._litellm_once(model, system, user, min(max_tokens * 2, 8192))
            return text2, tin + tin2, tout + tout2
        return text, tin, tout

    def _litellm_once(self, model: str, system: str, user: str, max_tokens: int):
        import litellm

        litellm.drop_params = True  # e.g. reasoning models reject temperature; drop instead of failing
        sys_msg: dict = {"role": "system", "content": system}
        if model.startswith("anthropic/") and len(system) > 4000:
            sys_msg = {"role": "system", "content": [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]}
        kwargs = {}
        if model.startswith("gemini/"):
            kwargs["reasoning_effort"] = "low"  # thinking tokens are billed (and count on free quotas)
        try:
            resp = litellm.completion(model=model, max_tokens=max_tokens, temperature=0.4,
                                      messages=[sys_msg, {"role": "user", "content": user}],
                                      metadata={"studio_gateway": True}, num_retries=0, timeout=90, **kwargs)
        except litellm.RateLimitError as e:
            raise RateLimited(str(e)[:300], per_day=is_daily_limit(str(e))) from e
        except (litellm.ServiceUnavailableError, litellm.InternalServerError, litellm.Timeout,
                litellm.APIConnectionError) as e:
            # e.g. 503 "high demand" on gemini-3.8-flash: short cooldown, try the next candidate
            raise RateLimited(f"{type(e).__name__}: {str(e)[:200]}", overloaded=True) from e
        except (litellm.AuthenticationError, litellm.NotFoundError, litellm.PermissionDeniedError) as e:
            raise Unavailable(f"{type(e).__name__}: {str(e)[:160]}") from e
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        tin = int(getattr(usage, "prompt_tokens", 0) or 0)
        tout = int(getattr(usage, "completion_tokens", 0) or 0)
        if not text.strip():
            # empty reply (MAX_TOKENS spent on thinking, or an empty "stop"): billed, recorded, next candidate
            why = "MAX_TOKENS sem texto (aumente max_tokens/min_output_tokens)" \
                if getattr(resp.choices[0], "finish_reason", "") == "length" else "resposta vazia"
            raise Unavailable(f"{model}: {why}", usage={"tokens_in": tin, "tokens_out": tout})
        return text, tin, tout, getattr(resp.choices[0], "finish_reason", "") or ""

    # ================================================================== media
    def media(self, kind: str, route: str, units: float, run_fn, *, channel: str | None, video_id: str | None,
              agent: str = "produtor"):
        """Routed image/video/tts call. run_fn(cand) -> (result, usage)."""
        return self._route_call(kind, route, agent=agent, channel=channel, video_id=video_id, tier=None,
                                est_tokens=0, units=units, est_cost_fn=lambda c: units * self.unit_price(c),
                                run_fn=run_fn)


_installed = False


def install_litellm_callback(gw: Gateway) -> None:
    """Log LiteLLM calls that bypass the gateway (agent='untracked')."""
    global _installed
    if _installed or os.environ.get("STUDIO_NO_LITELLM_CALLBACK"):
        return
    try:
        import litellm
        from litellm.integrations.custom_logger import CustomLogger
    except Exception:  # pragma: no cover
        return

    class LedgerCallback(CustomLogger):
        def log_success_event(self, kwargs, response_obj, start_time, end_time):
            try:
                meta = (kwargs.get("litellm_params") or {}).get("metadata") or {}
                if meta.get("studio_gateway"):
                    return
                usage = getattr(response_obj, "usage", None)
                gw.record(kind="llm", agent="untracked", model=kwargs.get("model"), status="ok",
                          tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
                          tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
                          cost_usd=float(kwargs.get("response_cost") or 0.0), price_source="litellm_callback",
                          note="chamada fora do gateway")
            except Exception:
                pass

    litellm.callbacks = [*getattr(litellm, "callbacks", []), LedgerCallback()]
    _installed = True


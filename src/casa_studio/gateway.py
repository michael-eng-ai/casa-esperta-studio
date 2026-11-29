"""THE single choke point for every paid call (LLM tokens and fal.ai generation).

Every call: pick model by routing policy -> local cache -> estimate cost -> check budgets
(global / channel / agent, day / month; soft alert at 80%, hard block above the cap) -> call ->
record real usage in the SQLite ledger. Blocked calls are recorded too (status=blocked).

A LiteLLM callback (LedgerCallback) also catches any LiteLLM call made OUTSIDE the gateway and
logs it as agent='untracked', so nothing spends tokens invisibly.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Callable

from . import db
from .config import Settings, provider_of
from .pricing import gen_unit_price, llm_cost


class BudgetExceeded(RuntimeError):
    pass


Responder = Callable[[str, str, str], str]  # (agent, system, user) -> text


class Gateway:
    def __init__(self, settings: Settings, con: sqlite3.Connection, responder: Responder | None = None):
        self.s = settings
        self.con = con
        self.responder = responder
        if responder is None and settings.mock:
            from .mock_llm import mock_responder

            self.responder = mock_responder
        self.messages: list[str] = []  # human-readable alerts raised during this session
        if not settings.mock and responder is None:
            install_litellm_callback(self)

    # ------------------------------------------------------------------ budgets
    def _spent(self, period_col: str, period: str, col: str | None = None, key: str | None = None) -> float:
        sql = f"SELECT COALESCE(SUM(cost_usd),0) FROM ledger WHERE {period_col}=? AND status IN ('ok','downgraded')"
        params: list = [period]
        if col:
            sql += f" AND {col}=?"
            params.append(key)
        return float(db.one(self.con, sql, tuple(params)) or 0.0)

    def limits(self, channel: str | None, agent: str | None) -> list[tuple[str, str, str, float]]:
        """(scope, key, period_kind, cap_usd) for every limit that applies to a call."""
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
            if cap <= 0 or spent + est > cap:
                if settings.get("hard_block", True):
                    msg = (f"BLOQUEADO: limite {per} de {scope} '{key}' = US${cap:.2f}; gasto US${spent:.4f} "
                           f"+ estimativa US${est:.4f} passaria do teto.")
                    self._alert(scope, key, period, "hard", (spent + est) / cap if cap else 1.0, msg)
                    raise BudgetExceeded(msg)
            elif spent + est >= soft * cap:
                ratio = (spent + est) / cap
                self._alert(scope, key, period, "soft",  ratio,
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

    # ------------------------------------------------------------------ routing
    def resolve_model(self, agent: str, tier: str, channel: str | None) -> tuple[str, bool]:
        a = self.s.agents.get(agent, {})
        if tier == "final" and a.get("final_model"):
            down = float(self.s.budgets.get("settings", {}).get("downgrade_at_ratio", 0.6))
            if self.channel_burn_ratio(channel) >= down:
                return a.get("draft_model") or self.s.models["draft"], True
            return a["final_model"], False
        if tier == "review":
            return a.get("reviewer") or self.s.agents["revisor"]["model"], False
        return a.get("draft_model") or a.get("model") or self.s.models["draft"], False

    # ------------------------------------------------------------------ ledger
    def record(self, **kw) -> None:
        t = db.now()
        cols = dict(ts=t.isoformat(timespec="seconds"), day=t.strftime("%Y-%m-%d"), month=t.strftime("%Y-%m"),
                    mock=int(self.s.mock))
        cols.update(kw)
        keys = ",".join(cols)
        self.con.execute(f"INSERT INTO ledger({keys}) VALUES ({','.join('?' * len(cols))})", tuple(cols.values()))
        self.con.commit()

    # ------------------------------------------------------------------ LLM
    def complete(self, agent: str, system: str, user: str, *, channel: str | None = None,
                 video_id: str | None = None, tier: str = "draft", model: str | None = None) -> str:
        downgraded = False
        if model is None:
            model, downgraded = self.resolve_model(agent, tier, channel)
        use_model = model  # in mock mode we still price with the configured model (realistic simulation)
        max_tokens = int(self.s.agents.get(agent, {}).get("max_tokens", 1000))
        base = dict(kind="llm", channel=channel, agent=agent, provider=provider_of(model), model=model,
                    tier=tier, video_id=video_id)

        key = hashlib.sha256(f"{model}\x00{system}\x00{user}".encode()).hexdigest()
        if self.s.budgets.get("settings", {}).get("cache_llm", True):
            hit = self.con.execute("SELECT response FROM llm_cache WHERE key=?", (key,)).fetchone()
            if hit:
                self.record(**base, status="cache_hit", cost_usd=0.0, price_source="cache")
                return hit[0]

        est_in = (len(system) + len(user)) // 4
        est, _ = llm_cost(self.s, use_model, est_in, max_tokens)
        try:
            self.check(est, channel, agent)
        except BudgetExceeded as e:
            self.record(**base, status="blocked", cost_usd=0.0, note=str(e)[:300])
            raise

        if self.responder is not None:
            text = self.responder(agent, system, user)
            tin, tout = est_in, max(1, len(text) // 4)
            cost, src = llm_cost(self.s, use_model, tin, tout)
        else:
            text, tin, tout, cost, src = self._litellm(model, system, user, max_tokens)
        self.record(**base, status="downgraded" if downgraded else "ok", tokens_in=tin, tokens_out=tout,
                    cost_usd=cost, price_source=("mock:" + src) if self.s.mock else src)
        self.con.execute("INSERT OR REPLACE INTO llm_cache VALUES (?,?,?,?,?,?)",
                         (key, model, text, tin, tout, db.now().isoformat(timespec="seconds")))
        self.con.commit()
        return text

    def _litellm(self, model: str, system: str, user: str, max_tokens: int):
        import litellm

        litellm.drop_params = True  # e.g. reasoning models reject temperature; drop instead of failing
        sys_msg: dict = {"role": "system", "content": system}
        if provider_of(model) == "anthropic" and len(system) > 4000:
            # Anthropic prompt caching for the long shared style guide
            sys_msg = {"role": "system", "content": [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]}
        resp = litellm.completion(
            model=model, max_tokens=max_tokens, temperature=0.4,
            messages=[sys_msg, {"role": "user", "content": user}],
            metadata={"studio_gateway": True},
        )
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        tin = int(getattr(usage, "prompt_tokens", 0) or 0)
        tout = int(getattr(usage, "completion_tokens", 0) or 0)
        try:
            cost = float(litellm.completion_cost(completion_response=resp))
            src = "litellm"
            if cost <= 0:
                raise ValueError
        except Exception:
            cost, src = llm_cost(self.s, model, tin, tout)
        return text, tin, tout, cost, src

    # ------------------------------------------------------------------ generation (fal.ai)
    def preauthorize(self, kind: str, model_key: str, units: float, *, channel: str | None,
                     video_id: str | None, agent: str = "produtor") -> float:
        est = units * gen_unit_price(self.s, kind, model_key)
        try:
            self.check(est, channel, agent)
        except BudgetExceeded as e:
            self.record(kind=kind, channel=channel, agent=agent, provider="fal", model=model_key, units=units,
                        video_id=video_id, status="blocked", cost_usd=0.0, note=str(e)[:300])
            raise
        return est

    def record_generation(self, kind: str, model_key: str, units: float, *, channel: str | None,
                          video_id: str | None, agent: str = "produtor", note: str = "") -> float:
        cost = units * gen_unit_price(self.s, kind, model_key)
        self.record(kind=kind, channel=channel, agent=agent, provider="fal", model=model_key, units=units,
                    video_id=video_id, status="ok", cost_usd=cost,
                    price_source="mock:prices.yaml" if self.s.mock else "prices.yaml", note=note)
        return cost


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
                gw.record(kind="llm", agent="untracked", model=kwargs.get("model"),
                          provider=provider_of(str(kwargs.get("model", "?"))), status="ok",
                          tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
                          tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
                          cost_usd=float(kwargs.get("response_cost") or 0.0), price_source="litellm_callback",
                          note="chamada fora do gateway")
            except Exception:
                pass

    litellm.callbacks = [*getattr(litellm, "callbacks", []), LedgerCallback()]
    _installed = True

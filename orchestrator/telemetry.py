"""Step 10: observability. Every customer turn is recorded: channel, intent, route, tools, latency,
tokens, cost, escalation and guardrail flags. kpis() turns that into business numbers for management.

Token counting: every chat-model call in the process is wrapped once, and the usage is added to the
current turn (a context variable), so no agent code has to change.
"""
import contextvars
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

DB = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[1] / "data")) / "platform.db"
PRICE_IN, PRICE_OUT = 0.15 / 1e6, 0.60 / 1e6     # gpt-4o-mini USD per token (check current pricing)
_turn = contextvars.ContextVar("turn", default=None)


def _install_token_counter():
    try:
        from openai.resources.chat.completions import Completions
    except Exception:
        return
    if getattr(Completions.create, "_counted", False):
        return
    original = Completions.create

    def create(self, *args, **kwargs):
        r = original(self, *args, **kwargs)
        acc, usage = _turn.get(), getattr(r, "usage", None)
        if acc is not None and usage is not None:
            acc["prompt"] += usage.prompt_tokens or 0
            acc["completion"] += usage.completion_tokens or 0
            acc["calls"] += 1
        return r
    create._counted = True
    Completions.create = create


_install_token_counter()


def _db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS turns (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, thread_id TEXT, channel TEXT, intent TEXT, route TEXT,
        tools TEXT, latency_ms INTEGER, prompt_tokens INTEGER, completion_tokens INTEGER, llm_calls INTEGER,
        cost_usd REAL, escalated INTEGER, guardrail TEXT, verified INTEGER)""")
    return con


def start_turn():
    acc = {"prompt": 0, "completion": 0, "calls": 0, "t0": time.perf_counter()}
    _turn.set(acc)   # a mutable dict: model calls made in worker threads still add to it
    return acc


def end_turn(acc, thread_id, channel, result):
    latency = round((time.perf_counter() - acc["t0"]) * 1000)
    cost = acc["prompt"] * PRICE_IN + acc["completion"] * PRICE_OUT
    try:
        with _db() as con:
            con.execute("INSERT INTO turns (ts, thread_id, channel, intent, route, tools, latency_ms, prompt_tokens, "
                        "completion_tokens, llm_calls, cost_usd, escalated, guardrail, verified) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (datetime.now().isoformat(timespec="seconds"), thread_id, channel, result.get("intent"),
                         " > ".join(result.get("route", [])), ",".join(result.get("tools", [])), latency,
                         acc["prompt"], acc["completion"], acc["calls"], round(cost, 6),
                         int("escalate" in result.get("route", [])), result.get("guardrail") or "",
                         int(bool(result.get("verified")))))
    except sqlite3.Error:
        pass   # monitoring must never break the conversation
    return {"latency_ms": latency, "tokens": acc["prompt"] + acc["completion"], "cost_usd": round(cost, 6)}


def _pct(values, p):
    if not values:
        return 0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def kpis():
    """Business and operations numbers for the dashboard."""
    with _db() as con:
        turns = [dict(r) for r in con.execute("SELECT * FROM turns")]
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        cases = [dict(r) for r in con.execute("SELECT queue, priority, status FROM cases")] if "cases" in tables else []
        approvals = [dict(r) for r in con.execute("SELECT status FROM approvals")] if "approvals" in tables else []
        guard = [dict(r) for r in con.execute("SELECT kind FROM guardrail_events")] \
            if "guardrail_events" in tables else []
    convs = {}
    for t in turns:
        convs.setdefault(t["thread_id"], []).append(t)
    escalated = {k for k, v in convs.items() if any(t["escalated"] for t in v)}
    lat = [t["latency_ms"] for t in turns if t["guardrail"] not in ("prompt_injection", "too_long")]
    cost = sum(t["cost_usd"] for t in turns)

    def count(rows, key):
        out = {}
        for r in rows:
            out[r[key]] = out.get(r[key], 0) + 1
        return out
    return {
        "conversations": len(convs), "turns": len(turns),
        "containment_rate": round(100 * (len(convs) - len(escalated)) / len(convs), 1) if convs else 0,
        "escalations_by_queue": count(cases, "queue"),
        "avg_latency_ms": round(sum(lat) / len(lat)) if lat else 0, "p95_latency_ms": _pct(lat, 95),
        "total_cost_usd": round(cost, 4),
        "cost_per_conversation_usd": round(cost / len(convs), 5) if convs else 0,
        "avg_tokens_per_turn": round(sum(t["prompt_tokens"] + t["completion_tokens"] for t in turns) / len(turns))
        if turns else 0,
        "intents": count(turns, "intent"), "channels": count(turns, "channel"),
        "guardrail_events": count(guard, "kind"),
        "approvals": count(approvals, "status"),
        "latency_by_intent": {i: round(sum(t["latency_ms"] for t in turns if t["intent"] == i) /
                                       max(1, sum(1 for t in turns if t["intent"] == i)))
                              for i in {t["intent"] for t in turns}},
    }


def recent_turns(limit=30):
    with _db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM turns ORDER BY id DESC LIMIT ?", (limit,))]


if __name__ == "__main__":
    print(json.dumps(kpis(), indent=2))

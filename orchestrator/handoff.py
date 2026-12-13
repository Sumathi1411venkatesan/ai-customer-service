"""Step 6: human handoff.

When to escalate (rules in code; the AI only adds a mood/vulnerability signal):
  - customer asks for a person                         -> general queue
  - customer is angry                                  -> priority queue
  - the AI could not answer 2 times in a row           -> general queue
  - fraud above AED 10,000 (internal playbook)         -> fraud team, urgent
  - bereavement, serious illness, financial hardship   -> customer care team
  - identity verification locked                       -> security queue

The agent gets a case with an AI summary + the full conversation, so the customer never repeats themselves.
Cases live in the platform database (data/platform.db).
"""
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from openai import OpenAI

from orchestrator import bank_client as bank

DB = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[1] / "data")) / "platform.db"
client = OpenAI()
MODEL = "gpt-4o-mini"
FRAUD_LIMIT = 10_000        # from the internal agent playbook
PRIORITY_ORDER = {"urgent": 0, "high": 1, "normal": 2}

VULNERABLE = re.compile(r"\b(passed away|died|death|bereave\w*|funeral|cancer|terminal|serious(ly)? ill\w*|"
                        r"in hospital|lost my job|job loss|unemployed|can'?t pay|cannot pay|hardship|"
                        r"can'?t afford|struggling financially)\b", re.I)
FRAUD = re.compile(r"\b(fraud\w*|scam\w*|unauthori[sz]ed|stole|stolen|hacked|never made|didn'?t make|"
                   r"did not make|not me)\b", re.I)
AMOUNT = re.compile(r"(?:aed|dhs?|dirhams?)?\s*(\d{1,3}(?:,\d{3})+|\d{4,})(?:\.\d+)?", re.I)


def _db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS cases (
        id TEXT PRIMARY KEY, thread_id TEXT, customer_id TEXT, queue TEXT, priority TEXT, reason TEXT,
        summary TEXT, ticket_id TEXT, status TEXT, agent TEXT, created_at TEXT, updated_at TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS case_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, ts TEXT, role TEXT, text TEXT,
        delivered INTEGER DEFAULT 0)""")
    return con


def now():
    return datetime.now().isoformat(timespec="seconds")


# ---------------- 1. Should we escalate? ----------------
def check_rules(message, sentiment=None, vulnerable_flag=False):
    """Returns {queue, priority, reason} or None. Rules first; the AI signals only add to them."""
    amounts = [float(a.replace(",", "")) for a in AMOUNT.findall(message)]
    if FRAUD.search(message) and amounts and max(amounts) > FRAUD_LIMIT:
        return {"queue": "fraud", "priority": "urgent", "reason": f"possible fraud above AED {FRAUD_LIMIT:,}"}
    if VULNERABLE.search(message) or vulnerable_flag:
        return {"queue": "customer_care", "priority": "high", "reason": "customer may be in a vulnerable situation"}
    if sentiment == "angry":
        return {"queue": "priority", "priority": "high", "reason": "customer is upset"}
    return None


# ---------------- 2. Create the case with an AI summary ----------------
def summarise(history, customer, reason):
    convo = "\n".join(f"{h['role']}: {h['text']}" for h in history[-16:])
    prompt = f"""Write a handoff note for a bank contact-centre agent. Be factual and short. Use only the conversation.
Escalation reason: {reason}
Customer: {customer or 'not verified'}

Conversation:
{convo}

Return JSON: {{"request": "what the customer needs, one sentence",
"done_so_far": ["what the AI already did or told them"],
"customer_mood": "calm | frustrated | angry | distressed",
"suggested_next_step": "one sentence"}}"""
    try:
        r = client.chat.completions.create(model=MODEL, temperature=0, response_format={"type": "json_object"},
                                           messages=[{"role": "user", "content": prompt}])
        return json.loads(r.choices[0].message.content)
    except Exception:
        return {"request": "See conversation", "done_so_far": [], "customer_mood": "unknown",
                "suggested_next_step": "Read the conversation and contact the customer."}


def create_case(thread_id, customer_id, verified, history, queue, priority, reason):
    with _db() as con:
        open_case = con.execute("SELECT id FROM cases WHERE thread_id=? AND status!='resolved'",
                                (thread_id,)).fetchone()
    if open_case:                                    # never two open cases for one conversation
        return get_case(open_case["id"])
    customer = None
    if verified and customer_id:
        c = bank.customer(customer_id)
        customer = f"{c['full_name']} ({customer_id}, {c['segment']}, verified)"
    summary = summarise(history, customer, reason)
    cid = "CASE-" + uuid.uuid4().hex[:6].upper()
    ticket_id = None
    if verified and customer_id:                     # CRM ticket only for a known customer
        cat = "dispute" if queue == "fraud" else "complaint" if queue == "priority" else "general"
        t = bank.create_ticket(customer_id, cat, "urgent" if priority == "urgent" else "high",
                               f"Handoff: {summary.get('request', reason)}"[:120],
                               json.dumps(summary)[:2000], f"tkt-{cid}")
        ticket_id = t["ticket_id"]
    with _db() as con:
        con.execute("INSERT INTO cases VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cid, thread_id, customer_id if verified else None, queue, priority, reason,
                     json.dumps(summary), ticket_id, "waiting", None, now(), now()))
        for h in history:
            con.execute("INSERT INTO case_messages (case_id, ts, role, text, delivered) VALUES (?,?,?,?,1)",
                        (cid, now(), "customer" if h["role"] == "customer" else "ai", h["text"]))
    return get_case(cid)


# ---------------- 3. Queue and conversation ----------------
def get_case(case_id):
    with _db() as con:
        r = con.execute("SELECT * FROM cases WHERE id=?", (case_id,)).fetchone()
        if not r:
            return None
        msgs = [dict(m) for m in con.execute("SELECT * FROM case_messages WHERE case_id=? ORDER BY id", (case_id,))]
    return {**dict(r), "summary": json.loads(r["summary"]), "messages": msgs}


def list_cases(status=None):
    sql = "SELECT * FROM cases" + (" WHERE status=?" if status else " WHERE status!='resolved'")
    with _db() as con:
        rows = [dict(r) for r in con.execute(sql, (status,) if status else ())]
    rows.sort(key=lambda r: (PRIORITY_ORDER.get(r["priority"], 9), r["created_at"]))
    for r in rows:
        r["summary"] = json.loads(r["summary"])
    return rows


def queue_position(case):
    waiting = [c["id"] for c in list_cases("waiting") if c["queue"] == case["queue"]]
    return waiting.index(case["id"]) + 1 if case["id"] in waiting else 0


def customer_message(case_id, text):
    """Customer writes while a human has the case: store it, return agent replies not yet delivered."""
    with _db() as con:
        con.execute("INSERT INTO case_messages (case_id, ts, role, text, delivered) VALUES (?,?,?,?,1)",
                    (case_id, now(), "customer", text))
        new = [dict(m) for m in con.execute("SELECT * FROM case_messages WHERE case_id=? AND role='agent' "
                                            "AND delivered=0 ORDER BY id", (case_id,))]
        con.execute("UPDATE case_messages SET delivered=1 WHERE case_id=? AND role='agent'", (case_id,))
        con.execute("UPDATE cases SET updated_at=? WHERE id=?", (now(), case_id))
    return new


def take_case(case_id, agent):
    with _db() as con:
        con.execute("UPDATE cases SET status='with_agent', agent=?, updated_at=? WHERE id=?", (agent, now(), case_id))
        con.execute("INSERT INTO case_messages (case_id, ts, role, text, delivered) VALUES (?,?,?,?,0)",
                    (case_id, now(), "agent", f"Hello, this is {agent} from Horizon Bank. I've read your "
                                             f"conversation and I'm here to help."))


def agent_reply(case_id, agent, text):
    with _db() as con:
        con.execute("INSERT INTO case_messages (case_id, ts, role, text, delivered) VALUES (?,?,?,?,0)",
                    (case_id, now(), "agent", text))
        con.execute("UPDATE cases SET updated_at=? WHERE id=?", (now(), case_id))


def resolve(case_id, agent, note=""):
    case = get_case(case_id)
    if case and case["ticket_id"]:
        try:
            bank.update_ticket(case["ticket_id"], "resolved")
        except bank.BankError:
            pass
    with _db() as con:
        con.execute("UPDATE cases SET status='resolved', agent=?, updated_at=? WHERE id=?", (agent, now(), case_id))
        con.execute("INSERT INTO case_messages (case_id, ts, role, text, delivered) VALUES (?,?,?,?,1)",
                    (case_id, now(), "system", f"Resolved by {agent}. {note}"))


def pending_agent_messages(case_id):
    """Agent replies the customer has not seen yet (the customer app checks this without sending a message)."""
    with _db() as con:
        new = [dict(m) for m in con.execute("SELECT * FROM case_messages WHERE case_id=? AND role='agent' "
                                            "AND delivered=0 ORDER BY id", (case_id,))]
        con.execute("UPDATE case_messages SET delivered=1 WHERE case_id=? AND role='agent'", (case_id,))
    return new

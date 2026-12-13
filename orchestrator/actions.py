"""Step 5: business actions, controlled by risk level.

  Level 1  low risk      ticket, SMS            -> AI does it automatically
  Level 2  protective    card block             -> customer must confirm ("yes") in the next message
  Level 3  moves money   fee refund             -> waits in the approval queue for a staff member

Every write uses an idempotency key built from the action ID, so a retry never repeats an action.
The approval queue lives in the platform's own database (data/platform.db), not in the bank systems.
"""
import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from orchestrator import bank_client as bank

DB = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[1] / "data")) / "platform.db"
CONFIRM_MINUTES = 5          # a pending confirmation expires after this
GOODWILL_LIMIT = 250.0       # from the internal agent playbook; above this needs a team leader

YES = re.compile(r"^\s*(yes|yes please|yes,? (block|go ahead|do it|confirm)\b.*|confirm(ed)?|go ahead|"
                 r"please do|ok(ay)?,? (block|do it|go ahead)\b.*|y)\s*[.!]*\s*$", re.I)
NO = re.compile(r"^\s*(no|no thanks|no,? .*|don'?t|do not.*|cancel.*|stop|n)\s*[.!]*\s*$", re.I)


def is_yes(text):
    return bool(YES.match(text))


def is_no(text):
    return bool(NO.match(text))


def _db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS approvals (
        id TEXT PRIMARY KEY, customer_id TEXT, type TEXT, payload TEXT, status TEXT,
        requested_at TEXT, decided_by TEXT, decided_at TEXT, result TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS action_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, customer_id TEXT, action TEXT, level INTEGER,
        detail TEXT)""")
    return con


def now():
    return datetime.now().isoformat(timespec="seconds")


def log(customer_id, action, level, detail):
    with _db() as con:
        con.execute("INSERT INTO action_log (ts, customer_id, action, level, detail) VALUES (?,?,?,?,?)",
                    (now(), customer_id, action, level, json.dumps(detail, default=str)))


# ---------------- Level 1: automatic ----------------
def create_ticket(customer_id, category, priority, subject, description):
    key = "tkt-" + uuid.uuid4().hex
    t = bank.create_ticket(customer_id, category, priority, subject, description, key)
    bank.send_sms(customer_id, "ticket_created", {"ticket_id": t["ticket_id"]}, "sms-" + key)
    log(customer_id, "create_ticket", 1, {"ticket_id": t["ticket_id"], "category": category})
    return {"ticket_id": t["ticket_id"], "status": "open", "sms_sent": True}


# ---------------- Level 2: customer confirmation ----------------
def propose_card_block(customer_id, card_type, reason):
    """Does NOT block. Prepares the action; the customer must confirm in their next message."""
    card = next((c for c in bank.cards(customer_id) if c["type"].lower() == card_type.lower()), None)
    if not card:
        return {"error": f"No {card_type} card found"}
    if card["status"] == "blocked":
        return {"error": f"The {card['type']} card ending {card['last4']} is already blocked"}
    pending = {"id": "ACT-" + uuid.uuid4().hex[:8].upper(), "type": "block_card", "customer_id": customer_id,
               "card_id": card["card_id"], "card_type": card["type"], "last4": card["last4"], "reason": reason,
               "expires": (datetime.now() + timedelta(minutes=CONFIRM_MINUTES)).isoformat(timespec="seconds")}
    log(customer_id, "propose_card_block", 2, pending)
    return {"status": "needs_customer_confirmation", "_pending_action": pending,
            "tell_customer": f"Ask the customer to reply YES to block the {card['type']} card ending "
                             f"{card['last4']}, or NO to cancel. Blocking cannot be undone; a new card is issued."}


def execute_pending(pending, customer_id):
    """Runs only after the customer said yes. Checked by code, not by the AI."""
    if pending["customer_id"] != customer_id:
        return "This request belongs to a different session, so I cancelled it."
    if datetime.now().isoformat() > pending["expires"]:
        return "That request expired for your security. Please ask again if you still want to block the card."
    aid = pending["id"]
    bank.block_card(pending["card_id"], customer_id, pending["reason"], f"blk-{aid}")
    t = bank.create_ticket(customer_id, "card", "high", f"Replacement {pending['card_type']} card",
                           f"Card ending {pending['last4']} blocked ({pending['reason']}). Issue a replacement.",
                           f"tkt-{aid}")
    bank.send_sms(customer_id, "card_blocked", {"last4": pending["last4"]}, f"sms-{aid}")
    log(customer_id, "block_card", 2, {"action_id": aid, "card": pending["last4"], "ticket": t["ticket_id"]})
    return (f"Done. Your {pending['card_type']} card ending {pending['last4']} is now blocked. "
            f"I've raised {t['ticket_id']} for a replacement card and sent you an SMS confirmation.")


# ---------------- Level 3: staff approval ----------------
def request_fee_refund(customer_id, fee_description, reason):
    """Creates an approval request. No money moves until a staff member approves."""
    accs = bank.accounts(customer_id)
    words = fee_description.lower()
    matches = [(a, t) for a in accs for t in bank.transactions(a["account_id"], customer_id, 50)
               if words in t["description"].lower() and not t["description"].upper().startswith("FEE REFUND")]
    if not matches:
        return {"error": f"No transaction matching '{fee_description}' found"}
    fees = [(a, t) for a, t in matches if "FEE" in t["description"].upper() and t["amount"] < 0]
    if not fees:
        return {"error": "Only bank fees can be refunded through this request"}
    acc, txn = fees[0]
    amount = round(-txn["amount"], 2)
    # One refund per fee: block a new request if one is pending or was already approved
    with _db() as con:
        prev = con.execute("SELECT id, status FROM approvals WHERE customer_id=? AND status IN ('pending','approved') "
                           "AND payload LIKE ?", (customer_id, f'%"{txn["txn_id"]}"%')).fetchone()
    if prev:
        return {"status": "already_refunded" if prev["status"] == "approved" else "already_requested",
                "reference": prev["id"], "fee": txn["description"], "amount": amount}
    aid = "APR-" + uuid.uuid4().hex[:6].upper()
    t = bank.create_ticket(customer_id, "account", "medium", f"Fee refund request: {txn['description']}",
                           f"Customer asks to refund AED {amount:.2f} ({reason}).", f"tkt-{aid}")
    payload = {"account_id": acc["account_id"], "txn_id": txn["txn_id"], "fee": txn["description"],
               "amount": amount, "reason": reason, "ticket_id": t["ticket_id"],
               "needs_team_leader": amount > GOODWILL_LIMIT}
    with _db() as con:
        con.execute("INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?,?)",
                    (aid, customer_id, "fee_refund", json.dumps(payload), "pending", now(), None, None, None))
    log(customer_id, "request_fee_refund", 3, {"approval_id": aid, **payload})
    return {"status": "submitted_for_approval", "reference": aid, "ticket_id": t["ticket_id"],
            "amount": amount, "note": "A staff member reviews it, usually within 1 working day. No money has moved yet."}


def list_approvals(status="pending", customer_id=None):
    sql, args = "SELECT * FROM approvals WHERE status=?", [status]
    if customer_id:
        sql += " AND customer_id=?"
        args.append(customer_id)
    with _db() as con:
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in con.execute(sql + " ORDER BY requested_at",
                                                                                      args)]


def decide(approval_id, approve, staff):
    with _db() as con:
        r = con.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
    if not r:
        return {"error": "approval not found"}
    if r["status"] != "pending":
        return {"error": f"already {r['status']}"}
    p, cid = json.loads(r["payload"]), r["customer_id"]
    if approve:
        res = bank.refund_fee(p["account_id"], cid, p["amount"], f"{p['fee']} goodwill", f"ref-{approval_id}")
        bank.send_sms(cid, "refund_approved", {"amount": f"{p['amount']:.2f}", "ticket_id": p["ticket_id"]},
                      f"sms-{approval_id}")
        bank.update_ticket(p["ticket_id"], "resolved")
        status = "approved"
    else:
        res = {}
        bank.send_sms(cid, "refund_rejected", {"ticket_id": p["ticket_id"]}, f"sms-{approval_id}")
        bank.update_ticket(p["ticket_id"], "closed")
        status = "rejected"
    with _db() as con:
        con.execute("UPDATE approvals SET status=?, decided_by=?, decided_at=?, result=? WHERE id=?",
                    (status, staff, now(), json.dumps(res), approval_id))
    log(cid, f"refund_{status}", 3, {"approval_id": approval_id, "staff": staff, **res})
    return {"approval_id": approval_id, "status": status, **res}

"""Data layer: all database logic lives here, with no web code.

Routes call these functions. Keeping logic separate makes it easy to test
and easy to swap SQLite for a real database later.
"""
import hashlib
import json
import os
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

# DATA_DIR lets containers keep the databases on a volume (Step 10)
DB_PATH = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[1] / "data")) / "bank.db"
MAX_VERIFY_ATTEMPTS = 3


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class Locked(Exception):
    pass


def connect():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def now():
    return datetime.now().isoformat(timespec="seconds")


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def audit(con, request_id, actor, action, target, details=None):
    con.execute("INSERT INTO audit_log (ts, request_id, actor, action, target, details) VALUES (?,?,?,?,?,?)",
                (now(), request_id, actor, action, target, json.dumps(details or {})))


# ---------- Idempotency ----------
def _hash(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def idem_lookup(con, key, endpoint, body):
    """Return the saved response if this key was already used, else None.
    Same key + different body = client bug -> Conflict."""
    r = con.execute("SELECT request_hash, status_code, response_json FROM idempotency_keys "
                    "WHERE idem_key=? AND endpoint=?", (key, endpoint)).fetchone()
    if r is None:
        return None
    if r["request_hash"] != _hash(body):
        raise Conflict("Idempotency-Key was already used with a different request body")
    return r["status_code"], json.loads(r["response_json"])


def idem_save(con, key, endpoint, body, status_code, response):
    con.execute("INSERT INTO idempotency_keys VALUES (?,?,?,?,?,?)",
                (key, endpoint, _hash(body), status_code, json.dumps(response), now()))


def run_idempotent(key, endpoint, body, action):
    """Run action(con) once per key. Replays return the first response.
    Everything happens in one transaction: the change and the saved key
    are committed together, or not at all."""
    con = connect()
    try:
        con.execute("BEGIN IMMEDIATE")  # lock, so two parallel retries cannot both run
        saved = idem_lookup(con, key, endpoint, body)
        if saved:
            con.rollback()
            code, resp = saved
            return code, resp, True
        code, resp = action(con)
        idem_save(con, key, endpoint, body, code, resp)
        con.commit()
        return code, resp, False
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# ---------- Core banking ----------
def get_customer(customer_id):
    with connect() as con:
        r = con.execute("SELECT customer_id, full_name, segment, preferred_language FROM customers "
                        "WHERE customer_id=?", (customer_id,)).fetchone()
    if not r:
        raise NotFound(f"Customer {customer_id} not found")
    return dict(r)


def verify_identity(customer_id, dob, phone_last4, request_id, actor):
    con = connect()
    try:
        r = con.execute("SELECT * FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
        if not r:
            raise NotFound(f"Customer {customer_id} not found")
        if r["failed_verifications"] >= MAX_VERIFY_ATTEMPTS:
            raise Locked("Too many failed attempts. Customer must contact a branch or human agent.")
        ok = r["dob"] == dob and r["phone"][-4:] == phone_last4
        if ok:
            con.execute("UPDATE customers SET failed_verifications=0 WHERE customer_id=?", (customer_id,))
        else:
            con.execute("UPDATE customers SET failed_verifications=failed_verifications+1 WHERE customer_id=?",
                        (customer_id,))
        audit(con, request_id, actor, "verify_identity", customer_id, {"result": "pass" if ok else "fail"})
        con.commit()
        left = MAX_VERIFY_ATTEMPTS if ok else MAX_VERIFY_ATTEMPTS - (r["failed_verifications"] + 1)
        return {"verified": ok, "customer_id": customer_id,
                "name": r["full_name"] if ok else None, "attempts_left": left}
    finally:
        con.close()


def _owned_account(con, account_id, customer_id):
    r = con.execute("SELECT * FROM accounts WHERE account_id=?", (account_id,)).fetchone()
    # Same message for "missing" and "not yours", so nobody can probe other accounts
    if not r or r["customer_id"] != customer_id:
        raise NotFound(f"Account {account_id} not found for this customer")
    return dict(r)


def get_accounts(customer_id):
    with connect() as con:
        return rows(con.execute("SELECT account_id, type, currency, balance, status FROM accounts "
                                "WHERE customer_id=?", (customer_id,)))


def get_balance(account_id, customer_id):
    with connect() as con:
        a = _owned_account(con, account_id, customer_id)
    return {k: a[k] for k in ("account_id", "type", "currency", "balance", "status")}


def get_transactions(account_id, customer_id, limit=5):
    with connect() as con:
        _owned_account(con, account_id, customer_id)
        return rows(con.execute("SELECT txn_id, ts, description, amount, channel FROM transactions "
                                "WHERE account_id=? ORDER BY ts DESC LIMIT ?", (account_id, limit)))


def get_cards(customer_id):
    with connect() as con:
        return rows(con.execute("SELECT card_id, type, last4, status, blocked_reason FROM cards "
                                "WHERE customer_id=?", (customer_id,)))


def block_card_action(card_id, customer_id, reason, request_id, actor):
    def action(con):
        c = con.execute("SELECT * FROM cards WHERE card_id=?", (card_id,)).fetchone()
        if not c or c["customer_id"] != customer_id:
            raise NotFound(f"Card {card_id} not found for this customer")
        if c["status"] != "blocked":
            con.execute("UPDATE cards SET status='blocked', blocked_reason=?, updated_at=? WHERE card_id=?",
                        (reason, now(), card_id))
            audit(con, request_id, actor, "block_card", card_id, {"reason": reason})
        return 200, {"card_id": card_id, "last4": c["last4"], "status": "blocked", "reason": reason}
    return action


MAX_REFUND = 1000.0  # hard limit in the bank system itself, whatever the AI or staff ask for


def refund_fee_action(account_id, customer_id, amount, reason, request_id, actor):
    def action(con):
        acc = _owned_account(con, account_id, customer_id)
        if not 0 < amount <= MAX_REFUND:
            raise ValueError(f"refund amount must be between 0 and {MAX_REFUND}")
        n = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] + 1
        txn_id = f"R{n:06d}"
        con.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?)",
                    (txn_id, account_id, now(), f"FEE REFUND - {reason}"[:80], amount, "refund"))
        new_balance = round(acc["balance"] + amount, 2)
        con.execute("UPDATE accounts SET balance=? WHERE account_id=?", (new_balance, account_id))
        audit(con, request_id, actor, "refund_fee", account_id, {"amount": amount, "reason": reason})
        return 201, {"txn_id": txn_id, "amount": amount, "new_balance": new_balance}
    return action


# ---------- CRM / tickets ----------
def create_ticket_action(customer_id, category, priority, subject, description, request_id, actor):
    def action(con):
        if not con.execute("SELECT 1 FROM customers WHERE customer_id=?", (customer_id,)).fetchone():
            raise NotFound(f"Customer {customer_id} not found")
        n = con.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] + 1
        tid = f"TKT-{n:04d}"
        ts = now()
        con.execute("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?)",
                    (tid, customer_id, category, priority, subject, description, "open", ts, ts))
        audit(con, request_id, actor, "create_ticket", tid, {"category": category, "priority": priority})
        return 201, {"ticket_id": tid, "status": "open", "created_at": ts}
    return action


def get_ticket(ticket_id):
    with connect() as con:
        r = con.execute("SELECT * FROM tickets WHERE ticket_id=?", (ticket_id,)).fetchone()
    if not r:
        raise NotFound(f"Ticket {ticket_id} not found")
    return dict(r)


def list_tickets(customer_id):
    with connect() as con:
        return rows(con.execute("SELECT ticket_id, category, priority, subject, status, updated_at "
                                "FROM tickets WHERE customer_id=? ORDER BY created_at DESC", (customer_id,)))


VALID_STATUS = {"open", "in_progress", "resolved", "closed"}


def update_ticket_status(ticket_id, status, request_id, actor):
    if status not in VALID_STATUS:
        raise ValueError(f"status must be one of {sorted(VALID_STATUS)}")
    con = connect()
    try:
        cur = con.execute("UPDATE tickets SET status=?, updated_at=? WHERE ticket_id=?", (status, now(), ticket_id))
        if cur.rowcount == 0:
            raise NotFound(f"Ticket {ticket_id} not found")
        audit(con, request_id, actor, "update_ticket", ticket_id, {"status": status})
        con.commit()
    finally:
        con.close()
    return get_ticket(ticket_id)


# ---------- Notifications ----------
TEMPLATES = {
    "card_blocked": "Dear {name}, your card ending {last4} has been blocked. If this was not you, call us.",
    "ticket_created": "Dear {name}, your request {ticket_id} is registered. We will update you soon.",
    "ticket_update": "Dear {name}, your request {ticket_id} is now {status}.",
    "refund_approved": "Dear {name}, a fee refund of AED {amount} has been credited to your account. Ref {ticket_id}.",
    "refund_rejected": "Dear {name}, your refund request {ticket_id} could not be approved. Please call us for details.",
}


def send_notification_action(customer_id, channel, template, params, request_id, actor):
    def action(con):
        c = con.execute("SELECT full_name FROM customers WHERE customer_id=?", (customer_id,)).fetchone()
        if not c:
            raise NotFound(f"Customer {customer_id} not found")
        if template not in TEMPLATES:
            raise ValueError(f"template must be one of {sorted(TEMPLATES)}")
        try:
            msg = TEMPLATES[template].format(name=c["full_name"], **params)
        except KeyError as e:
            raise ValueError(f"missing template value: {e}")
        nid = "N-" + uuid.uuid4().hex[:8].upper()
        # Mock: we only record it. A real system would call an SMS/email provider here.
        con.execute("INSERT INTO notifications VALUES (?,?,?,?,?,?,?)",
                    (nid, customer_id, channel, template, msg, "sent", now()))
        audit(con, request_id, actor, "send_notification", nid, {"template": template, "channel": channel})
        return 201, {"notification_id": nid, "status": "sent", "message": msg}
    return action


def list_notifications(customer_id):
    with connect() as con:
        return rows(con.execute("SELECT notification_id, channel, template, message, status, created_at "
                                "FROM notifications WHERE customer_id=? ORDER BY created_at DESC", (customer_id,)))


def recent_audit(limit=20):
    with connect() as con:
        return rows(con.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)))

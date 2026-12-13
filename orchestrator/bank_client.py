"""Small client for the Step 1 bank systems. Agents call the bank only through this file."""
import os
import time

import requests
from dotenv import load_dotenv

load_dotenv()
BASE = os.getenv("BANK_URL", "http://localhost:8100")
HEADERS = {"X-API-Key": os.getenv("BANK_API_KEY", "dev-bank-key")}


class BankError(Exception):
    def __init__(self, status, detail):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


def _call(method, path, retries=2, idem_key=None, **kw):
    headers = dict(HEADERS)
    if idem_key:
        headers["Idempotency-Key"] = idem_key
        retries = max(retries, 2)   # a write with an idempotency key is safe to retry
    for attempt in range(retries + 1):
        try:
            r = requests.request(method, BASE + path, headers=headers, timeout=5, **kw)
        except requests.RequestException as e:
            # Retry only reads. A write is retried only with an Idempotency-Key (Step 5).
            if (method == "GET" or idem_key) and attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise BankError(503, f"bank system unreachable: {e}")
        if r.status_code >= 500 and (method == "GET" or idem_key) and attempt < retries:
            time.sleep(0.5 * (attempt + 1))
            continue
        if r.status_code >= 400:
            raise BankError(r.status_code, r.json().get("detail", r.text))
        return r.json()


def verify(customer_id, dob, phone_last4):
    return _call("POST", "/core/verify", retries=0,
                 json={"customer_id": customer_id, "dob": dob, "phone_last4": phone_last4})


def customer(cid):
    return _call("GET", f"/core/customers/{cid}")


def accounts(cid):
    return _call("GET", f"/core/customers/{cid}/accounts")


def transactions(account_id, cid, limit=5):
    return _call("GET", f"/core/accounts/{account_id}/transactions",
                 params={"customer_id": cid, "limit": limit})


def cards(cid):
    return _call("GET", f"/core/customers/{cid}/cards")


def tickets(cid):
    return _call("GET", f"/crm/customers/{cid}/tickets")


def ticket(ticket_id):
    return _call("GET", f"/crm/tickets/{ticket_id}")


# ---------- writes (Step 5): always with an idempotency key ----------
def block_card(card_id, cid, reason, key):
    return _call("POST", f"/core/cards/{card_id}/block", idem_key=key, json={"customer_id": cid, "reason": reason})


def create_ticket(cid, category, priority, subject, description, key):
    return _call("POST", "/crm/tickets", idem_key=key, json={
        "customer_id": cid, "category": category, "priority": priority,
        "subject": subject[:120], "description": description[:2000]})


def update_ticket(ticket_id, status):
    return _call("PATCH", f"/crm/tickets/{ticket_id}", retries=0, json={"status": status})


def send_sms(cid, template, params, key):
    return _call("POST", "/notify/send", idem_key=key,
                 json={"customer_id": cid, "channel": "sms", "template": template, "params": params})


def refund_fee(account_id, cid, amount, reason, key):
    return _call("POST", f"/core/accounts/{account_id}/refund", idem_key=key,
                 json={"customer_id": cid, "amount": amount, "reason": reason})


def notifications(cid):
    return _call("GET", f"/notify/customers/{cid}")

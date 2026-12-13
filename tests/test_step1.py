"""Step 1 checks. Start the service first, then run:  python tests/test_step1.py"""
import os
import uuid

import requests
from dotenv import load_dotenv

load_dotenv()
BASE = os.getenv("BANK_URL", "http://localhost:8100")
H = {"X-API-Key": os.getenv("BANK_API_KEY", "dev-bank-key")}
results = []


def check(name, ok, info=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {info}")


def post(path, body, key=None):
    h = dict(H)
    if key:
        h["Idempotency-Key"] = key
    return requests.post(BASE + path, json=body, headers=h, timeout=5)


r = requests.get(f"{BASE}/health", timeout=5)
check("1. health", r.status_code == 200 and r.json()["db"], r.text)

r = requests.get(f"{BASE}/core/customers/C1001", timeout=5)
check("2. no API key -> 401", r.status_code == 401)

r = post("/core/verify", {"customer_id": "C1001", "dob": "1985-03-12", "phone_last4": "1001"})
check("3. identity verified", r.json().get("verified") is True, r.json().get("name"))

r = post("/core/verify", {"customer_id": "C1003", "dob": "2000-01-01", "phone_last4": "0000"})
check("4. wrong details -> not verified", r.json().get("verified") is False,
      f"attempts_left={r.json().get('attempts_left')}")

r = requests.get(f"{BASE}/core/accounts/A100101/balance", params={"customer_id": "C1001"}, headers=H, timeout=5)
check("5. balance", r.status_code == 200, f"{r.json().get('currency')} {r.json().get('balance')}")

r = requests.get(f"{BASE}/core/accounts/A100101/balance", params={"customer_id": "C1002"}, headers=H, timeout=5)
check("6. other customer's account -> 404", r.status_code == 404)

r = requests.get(f"{BASE}/core/accounts/A100101/transactions", params={"customer_id": "C1001", "limit": 3},
                 headers=H, timeout=5)
check("7. last 3 transactions", r.status_code == 200 and len(r.json()) == 3, r.json()[0]["description"])

# ----- Idempotency: the key feature of this step -----
key = "tkt-" + uuid.uuid4().hex
body = {"customer_id": "C1001", "category": "dispute", "priority": "high",
        "subject": "Unknown transaction", "description": "I did not make the AED 4999 online purchase."}
r1 = post("/crm/tickets", body, key)
r2 = post("/crm/tickets", body, key)  # same request again, like a network retry
check("8. ticket created", r1.status_code == 201, r1.json().get("ticket_id"))
check("9. retry with same key -> same ticket, no duplicate",
      r1.json().get("ticket_id") == r2.json().get("ticket_id") and r2.headers.get("Idempotent-Replayed") == "true",
      f"replayed={r2.headers.get('Idempotent-Replayed')}")

r3 = post("/crm/tickets", {**body, "priority": "low"}, key)
check("10. same key, different body -> 409", r3.status_code == 409)

r = post("/crm/tickets", body)
check("11. missing Idempotency-Key -> 422", r.status_code == 422)

card_key = "blk-" + uuid.uuid4().hex
b = {"customer_id": "C1001", "reason": "suspicious_transaction"}
r1 = post("/core/cards/K10011/block", b, card_key)
r2 = post("/core/cards/K10011/block", b, card_key)
check("12. card blocked once, retry replayed", r1.json().get("status") == "blocked"
      and r2.headers.get("Idempotent-Replayed") == "true")

r = post("/notify/send", {"customer_id": "C1001", "channel": "sms", "template": "card_blocked",
                          "params": {"last4": "4100"}}, "ntf-" + uuid.uuid4().hex)
check("13. SMS notification", r.status_code == 201, r.json().get("message", "")[:60])

r = requests.get(f"{BASE}/audit", params={"limit": 5}, headers=H, timeout=5)
check("14. audit log has entries", r.status_code == 200 and len(r.json()) > 0,
      ", ".join(a["action"] for a in r.json()))

print(f"\n{sum(results)}/{len(results)} checks passed")

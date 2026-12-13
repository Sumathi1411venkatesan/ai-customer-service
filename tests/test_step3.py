"""Step 3 checks: routing, verification gate and memory across turns.
Before running: re-create the database and start the bank service (Step 1).
Run:  python tests/test_step3.py
"""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator.graph import chat  # noqa: E402

results = []


def turn(thread, msg, expect_node, must=None, must_not=None, label=""):
    r = chat(msg, thread)
    text = r["reply"].lower()
    ok = expect_node in r["route"]
    ok = ok and (must is None or must.lower() in text)
    ok = ok and (must_not is None or must_not.lower() not in text)
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}")
    print(f"      You: {msg}")
    print(f"      Bot: {r['reply'][:160].replace(chr(10), ' | ')}")
    print(f"      route: {' > '.join(r['route'])}  verified={r['verified']}")
    return r


a = "test-" + uuid.uuid4().hex[:6]
turn(a, "Hi", "greet", label="1. greeting")
turn(a, "How much is a replacement debit card?", "knowledge", must="50", label="2. policy question, no login")
turn(a, "And for a credit card?", "knowledge", must="75", label="3. follow-up uses memory")
turn(a, "What is my account balance?", "ask_verification", must="verify", must_not="AED",
     label="4. account data blocked until verified")
turn(a, "C1001, 1985-03-12, 1001", "account_info", must="AED", label="5. verified, original request resumed")
turn(a, "Show my last 3 transactions", "account_info", must="UNKNOWN MERCHANT",
     label="6. no second verification in same conversation")
turn(a, "What about my savings account?", "account_info", must="Savings", label="7. follow-up on account")
turn(a, "Do I have any complaints open?", "complaint_status", label="8. complaint status")
turn(a, "Is my debit card active?", "card_issue", must="4100", label="9. card status")

b = "test-" + uuid.uuid4().hex[:6]
turn(b, "What's my balance?", "ask_verification", label="10. new conversation starts unverified")
turn(b, "C1003, 2000-01-01, 0000", "verify", must="attempts left", must_not="AED", label="11. wrong details refused")
turn(b, "I want to speak to a real person", "escalate", label="12. human handoff")

print(f"\n{sum(results)}/{len(results)} checks passed")

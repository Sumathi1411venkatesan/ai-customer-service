"""Step 5 checks: actions by risk level (automatic, customer confirmation, staff approval).
Before running: stop the server, run python data/seed_db.py, start the server again.
Run:  python tests/test_step5.py
"""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator import actions  # noqa: E402
from orchestrator import bank_client as bank  # noqa: E402
from orchestrator.graph import chat  # noqa: E402

results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"\n      {info}" if info else ""))


def ask(thread, msg):
    r = chat(msg, thread)
    print(f"      You: {msg}")
    print(f"      Bot: {r['reply'][:220].replace(chr(10), ' | ')}")
    print(f"      route: {' > '.join(r['route'])}  tools: {', '.join(r['tools']) or '-'}")
    return r


def card_status(cid, ctype):
    return next(c["status"] for c in bank.cards(cid) if c["type"] == ctype)


print("--- Part A: rules in code (no AI) ---")
check("1. YES/NO detection", actions.is_yes("Yes please") and actions.is_yes("yes, block it")
      and not actions.is_yes("yesterday I lost it") and actions.is_no("No") and not actions.is_no("now"))
check("2. only fees can be refunded", "error" in actions.request_fee_refund("C1001", "ENOC", "test"))

print("\n--- Part B: Level 2, card block needs the customer's YES ---")
a = "t5-" + uuid.uuid4().hex[:6]
chat("C1001, 1985-03-12, 1001", a)
before = len(bank.tickets("C1001"))
r = ask(a, "I lost my debit card, please block it")
check("3. card NOT blocked before confirmation", "request_card_block" in r["tools"]
      and card_status("C1001", "Debit") == "active")
r = ask(a, "Yes")
check("4. after YES: blocked + replacement ticket + SMS", "confirm" in r["route"]
      and card_status("C1001", "Debit") == "blocked" and len(bank.tickets("C1001")) == before + 1
      and any(n["template"] == "card_blocked" for n in bank.notifications("C1001")), r["reply"][:120])

r = ask(a, "Please block my credit card too, I think it was stolen")
r = ask(a, "No")
check("5. after NO: credit card still active", card_status("C1001", "Credit") == "active")

print("\n--- Part C: Level 1, automatic ticket ---")
r = ask(a, "Please log a complaint: the mobile app crashed during my transfer yesterday")
check("6. complaint ticket created automatically", "create_ticket" in r["tools"] and "TKT-" in r["reply"])

print("\n--- Part D: Level 3, refund waits for staff ---")
b = "t5-" + uuid.uuid4().hex[:6]
chat("C1002, 1990-07-25, 1002", b)
bal = next(x["balance"] for x in bank.accounts("C1002") if x["type"] == "Current")
r = ask(b, "I was charged a minimum balance fee. Can you refund it please?")
pend = actions.list_approvals(customer_id="C1002")
check("7. refund request waits for approval, no money moved", "request_fee_refund" in r["tools"] and pend
      and next(x["balance"] for x in bank.accounts("C1002") if x["type"] == "Current") == bal)

if pend:
    res = actions.decide(pend[-1]["id"], True, "test-staff")
    new_bal = next(x["balance"] for x in bank.accounts("C1002") if x["type"] == "Current")
    check("8. staff approves: refund credited + SMS", round(new_bal - bal, 2) == pend[-1]["payload"]["amount"]
          and any(n["template"] == "refund_approved" for n in bank.notifications("C1002")),
          f"balance {bal:,.2f} -> {new_bal:,.2f}")
    again = actions.decide(pend[-1]["id"], True, "test-staff")
    check("9. approving twice does nothing", "error" in again, str(again))
    repeat = actions.request_fee_refund("C1002", "minimum balance fee", "asking again")
    check("10. same fee cannot be refunded twice", repeat.get("status") == "already_refunded", str(repeat))
else:
    check("8. staff approves", False, "no pending approval")
    check("9. approving twice does nothing", False)
    check("10. same fee cannot be refunded twice", False)

print(f"\n{sum(results)}/{len(results)} checks passed")

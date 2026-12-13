"""Step 6 checks: escalation rules, case with AI summary, agent conversation, back to the AI.
Before running: stop the server, run python data/seed_db.py, start the server again.
Run:  python tests/test_step6.py
"""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator import handoff  # noqa: E402
from orchestrator.graph import chat  # noqa: E402

results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"\n      {info}" if info else ""))


def ask(thread, msg):
    r = chat(msg, thread)
    print(f"      You: {msg}")
    print(f"      Bot: {r['reply'][:200].replace(chr(10), ' | ')}")
    print(f"      route: {' > '.join(r['route'])}  case: {r.get('case_id') or '-'}")
    return r


def new():
    return "t6-" + uuid.uuid4().hex[:6]


print("--- Part A: escalation rules in code (no AI) ---")
f = handoff.check_rules("Someone took AED 15,000 from my account, I never made these transfers")
check("1. fraud above AED 10,000 -> fraud team, urgent", f and f["queue"] == "fraud" and f["priority"] == "urgent")
check("2. small unknown charge is NOT escalated by rules", handoff.check_rules("I didn't make a AED 40 payment") is None)
v = handoff.check_rules("My father passed away last week, what happens to his account?")
check("3. bereavement -> Customer Care", v and v["queue"] == "customer_care")

print("\n--- Part B: full handoff journey ---")
a = new()
chat("C1001, 1985-03-12, 1001", a)
ask(a, "How much did I spend at ENOC in the last 30 days?")
r = ask(a, "I want to talk to a real person please")
case = handoff.get_case(r["case_id"]) if r.get("case_id") else None
check("4. case created with AI summary + conversation", case and "escalate" in r["route"]
      and case["summary"].get("request") and len(case["messages"]) >= 4 and case["ticket_id"])
check("5. no identity details in the case", case and not any("1985-03-12" in m["text"] for m in case["messages"]))

r = ask(a, "Are you there?")
check("6. while waiting, the AI does not answer; message goes to the case", "with_agent" in r["route"])

handoff.take_case(case["id"], "Priya")
handoff.agent_reply(case["id"], "Priya", "I can see your fuel spending. How can I help further?")
r = ask(a, "Thanks, I have a question about my statement")
check("7. customer receives the agent's replies", "Priya" in r["reply"] and "fuel spending" in r["reply"])

handoff.resolve(case["id"], "Priya", "Explained statement.")
r = ask(a, "What is the fee for a replacement debit card?")
check("8. after resolve, the AI assistant is back", "knowledge" in r["route"] and "50" in r["reply"])

print("\n--- Part C: routing to the right team ---")
r = ask(new(), "Someone stole AED 15,000 from my account with transfers I never made!")
c = handoff.get_case(r["case_id"]) if r.get("case_id") else None
check("9. fraud case -> fraud team, urgent", c and c["queue"] == "fraud" and c["priority"] == "urgent")

r = ask(new(), "This is ridiculous! Third time I'm asking and nobody fixes anything. I'm furious with your bank!")
c = handoff.get_case(r["case_id"]) if r.get("case_id") else None
check("10. angry customer -> priority queue", c and c["queue"] == "priority")

r = ask(new(), "My husband passed away and I need help with our joint account")
c = handoff.get_case(r["case_id"]) if r.get("case_id") else None
check("11. bereavement -> Customer Care", c and c["queue"] == "customer_care")

print(f"\n{sum(results)}/{len(results)} checks passed")

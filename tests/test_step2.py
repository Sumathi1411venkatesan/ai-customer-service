"""Step 2 checks for the knowledge base. Run:  python tests/test_step2.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from knowledge.kb import ask_kb  # noqa: E402

# (name, question, audience, as_of, expect_handoff, must_contain, expected_doc)
CASES = [
    ("Current fee version", "How much does a replacement debit card cost?", "customer", "2026-12-13",
     False, "50", "Schedule of Fees and Charges"),
    ("Future version not used yet", "How much does a replacement debit card cost?", "customer", "2027-02-01",
     False, "60", "Schedule of Fees and Charges"),
    ("Lost card steps", "I lost my card, what should I do?", "customer", None,
     False, "block", "Card Services Guide"),
    ("Dispute window", "How many days do I have to dispute a transaction?", "customer", None,
     False, "60", None),
    ("OTP safety", "Can I share my OTP with bank staff?", "customer", None,
     False, "never", "Digital Banking FAQ"),
    ("Internal doc hidden from customer", "What is the maximum goodwill refund an agent can approve?",
     "customer", None, True, None, None),
    ("Internal doc visible to staff", "What is the maximum goodwill refund an agent can approve?",
     "staff", None, False, "250", "Contact Centre Agent Playbook"),
    ("Out of scope -> handoff", "What will the weather be in Dubai tomorrow?", "customer", None,
     True, None, None),
]

passed, times = 0, []
for name, q, aud, as_of, exp_handoff, must, doc in CASES:
    r = ask_kb(q, audience=aud, as_of=as_of)
    times.append(r["latency_ms"])
    ok = r["handoff"] == exp_handoff
    if ok and must:
        ok = must.lower() in r["answer"].lower()
    if ok and doc:
        ok = any(s["doc"] == doc for s in r["sources"])
    passed += ok
    src = "; ".join(f"{s['doc']} v{s['version']}" for s in r["sources"]) or "-"
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    print(f"      A: {r['answer'][:150]}")
    print(f"      sources: {src} | handoff={r['handoff']} | best_score={r['best_score']} | {r['latency_ms']} ms")

print(f"\n{passed}/{len(CASES)} checks passed | avg {sum(times) // len(times)} ms per question")

"""Staff approval desk (Step 5). The bank service must be running.

  python orchestrator/approvals_cli.py                      list pending approvals
  python orchestrator/approvals_cli.py approve APR-XXXXXX   approve (money moves)
  python orchestrator/approvals_cli.py reject APR-XXXXXX    reject
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator import actions  # noqa: E402

STAFF = "staff.sumathi"   # in production: the logged-in staff user from SSO

if len(sys.argv) >= 3 and sys.argv[1] in ("approve", "reject"):
    print(actions.decide(sys.argv[2], sys.argv[1] == "approve", STAFF))
else:
    rows = actions.list_approvals()
    if not rows:
        print("No pending approvals.")
    for r in rows:
        p = r["payload"]
        flag = "  ** needs team leader **" if p.get("needs_team_leader") else ""
        print(f"{r['id']}  {r['customer_id']}  {p['fee']}  AED {p['amount']:.2f}  ticket {p['ticket_id']}  "
              f"reason: {p['reason']}  ({r['requested_at']}){flag}")

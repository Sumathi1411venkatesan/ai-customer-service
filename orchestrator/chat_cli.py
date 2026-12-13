"""Talk to the orchestrator in the terminal. The bank service (Step 1) must be running.
Run:  python orchestrator/chat_cli.py      (type 'exit' to stop, 'new' for a new conversation)
"""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator.graph import chat  # noqa: E402

thread = uuid.uuid4().hex[:8]
print(f"Horizon Bank assistant (conversation {thread}). Type 'exit' to stop, 'new' to start over.\n")
while True:
    msg = input("You: ").strip()
    if msg.lower() == "exit":
        break
    if msg.lower() == "new":
        thread = uuid.uuid4().hex[:8]
        print(f"--- new conversation {thread} ---\n")
        continue
    if not msg:
        continue
    r = chat(msg, thread)
    print(f"Bot: {r['reply']}")
    tools = f" tools={', '.join(r['tools'])}" if r.get("tools") else ""
    tools += f" case={r['case_id']}" if r.get("case_id") else ""
    print(f"     [intent={r['intent']} route={' > '.join(r['route'])} verified={r['verified']}{tools}]\n")

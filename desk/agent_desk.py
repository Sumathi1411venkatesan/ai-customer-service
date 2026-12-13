"""Step 6: Agent Desk for human agents. The bank service must be running.
Run:  streamlit run desk/agent_desk.py
"""
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator import actions, handoff  # noqa: E402

st.set_page_config(page_title="Horizon Bank - Agent Desk", layout="wide")
QUEUE_LABEL = {"fraud": "Fraud team", "customer_care": "Customer Care", "security": "Security",
               "priority": "Priority", "general": "General"}
BADGE = {"urgent": "🔴 URGENT", "high": "🟠 HIGH", "normal": "🟢 normal"}

with st.sidebar:
    st.header("Agent")
    agent = st.text_input("Your name", value="Priya")   # in production: the logged-in agent from SSO
    queues = st.multiselect("My queues", list(QUEUE_LABEL), default=list(QUEUE_LABEL),
                            format_func=QUEUE_LABEL.get)
    st.button("🔄 Refresh")
    st.divider()
    st.subheader("Refund approvals")
    for a in actions.list_approvals():
        p = a["payload"]
        st.write(f"**{a['id']}** {a['customer_id']}: {p['fee']} AED {p['amount']:.2f}")
        c1, c2 = st.columns(2)
        if c1.button("Approve", key="ap" + a["id"]):
            st.success(actions.decide(a["id"], True, agent))
        if c2.button("Reject", key="rj" + a["id"]):
            st.warning(actions.decide(a["id"], False, agent))

st.title("🎧 Agent Desk")
cases = [c for c in handoff.list_cases() if c["queue"] in queues]
if not cases:
    st.info("No open cases. 🎉")
    st.stop()

left, right = st.columns([1, 2])
with left:
    st.subheader(f"Queue ({len(cases)})")
    labels = {c["id"]: f"{BADGE.get(c['priority'], '')}  {c['id']}  ·  {QUEUE_LABEL.get(c['queue'], c['queue'])}"
                       f"  ·  {c['status'].replace('_', ' ')}" for c in cases}
    chosen = st.radio("Cases", list(labels), format_func=labels.get, label_visibility="collapsed")

case = handoff.get_case(chosen)
s = case["summary"]
with right:
    st.subheader(f"{case['id']}  {BADGE.get(case['priority'], '')}")
    st.caption(f"Queue: {QUEUE_LABEL.get(case['queue'])} · Reason: {case['reason']} · "
               f"Customer: {case['customer_id'] or 'not verified'} · Ticket: {case['ticket_id'] or '-'} · "
               f"Opened {case['created_at']}")
    with st.container(border=True):
        st.markdown("**🤖 AI handoff summary**")
        st.write(f"**Request:** {s.get('request', '-')}")
        st.write(f"**Customer mood:** {s.get('customer_mood', '-')}")
        if s.get("done_so_far"):
            st.write("**Already done by the AI:**")
            for d in s["done_so_far"]:
                st.write(f"- {d}")
        st.write(f"**Suggested next step:** {s.get('suggested_next_step', '-')}")

    st.markdown("**Conversation**")
    icon = {"customer": "👤", "ai": "🤖", "agent": "🎧", "system": "ℹ️"}
    for m in case["messages"]:
        with st.chat_message("user" if m["role"] in ("customer", "system") else "assistant", avatar=icon[m["role"]]):
            st.write(m["text"])

    if case["status"] == "waiting":
        if st.button("✋ Take case", type="primary"):
            handoff.take_case(case["id"], agent)
            st.rerun()
    elif case["status"] == "with_agent":
        reply = st.chat_input(f"Reply to the customer as {case['agent']}")
        if reply:
            handoff.agent_reply(case["id"], case["agent"], reply)
            st.rerun()
        note = st.text_input("Resolution note")
        if st.button("✅ Resolve case"):
            handoff.resolve(case["id"], case["agent"], note)
            st.success("Resolved. The customer is back with the AI assistant.")
            st.rerun()

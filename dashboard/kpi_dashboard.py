"""Step 10: KPI dashboard for management and operations.
Run:  streamlit run dashboard/kpi_dashboard.py --server.port 8503
"""
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from orchestrator import telemetry  # noqa: E402

st.set_page_config(page_title="Horizon Bank - AI KPIs", page_icon="📊", layout="wide")
st.title("📊 AI Customer Service: KPIs")
st.caption("Practice project with fictional data. Costs use gpt-4o-mini list prices and exclude voice models.")
st.button("🔄 Refresh")

k = telemetry.kpis()
if not k["turns"]:
    st.info("No conversations yet. Chat in the customer app, then refresh.")
    st.stop()

st.subheader("Business")
c = st.columns(4)
c[0].metric("Conversations", k["conversations"])
c[1].metric("Containment rate", f"{k['containment_rate']}%", help="Conversations finished by the AI without a human")
c[2].metric("Cost per conversation", f"${k['cost_per_conversation_usd']:.4f}")
c[3].metric("Total AI cost", f"${k['total_cost_usd']:.4f}")

st.subheader("Operations")
c = st.columns(4)
c[0].metric("Avg latency", f"{k['avg_latency_ms']/1000:.1f}s")
c[1].metric("p95 latency", f"{k['p95_latency_ms']/1000:.1f}s", help="95% of turns are faster than this")
c[2].metric("Avg tokens per turn", k["avg_tokens_per_turn"])
c[3].metric("Pending approvals", k["approvals"].get("pending", 0))

left, right = st.columns(2)
with left:
    st.markdown("**What customers ask (turns by intent)**")
    st.bar_chart(k["intents"])
    st.markdown("**Escalations by team**")
    st.bar_chart(k["escalations_by_queue"] or {"none": 0})
with right:
    st.markdown("**Average latency by intent (ms)**")
    st.bar_chart(k["latency_by_intent"])
    st.markdown("**Guardrail events (security)**")
    st.bar_chart(k["guardrail_events"] or {"none": 0})

st.markdown("**Channels**")
st.write(k["channels"])
st.subheader("Recent turns (trace)")
st.dataframe(telemetry.recent_turns(), use_container_width=True, hide_index=True)

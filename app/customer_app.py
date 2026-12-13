"""Steps 7 + 8: customer app with chat and voice. Both channels use the same orchestrator.
The bank service must be running.  Run:  streamlit run app/customer_app.py --server.port 8502
"""
import hashlib
import sys
import time
import uuid
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.voice import speech_to_text, text_to_speech  # noqa: E402
from orchestrator import handoff  # noqa: E402
from orchestrator.graph import chat_stream  # noqa: E402

st.set_page_config(page_title="Horizon Bank - Assistant", page_icon="🏦")

STEP_LABEL = {"intake": "🔎 Understanding your request", "verify": "🔐 Checking your identity",
              "ask_verification": "🔐 Identity check needed", "knowledge": "📚 Searching bank policies",
              "account_info": "🏦 Accounts specialist", "card_issue": "💳 Cards specialist",
              "complaint_status": "🧾 Service specialist", "escalate": "🎧 Connecting you to a person",
              "with_agent": "🎧 Passing your message to the agent", "confirm": "✅ Carrying out your confirmed request",
              "greet": "👋 Hello", "finish_verify": "🔐 Verified", "guardrail_in": "🛡️ Blocked by safety check"}

ss = st.session_state
ss.setdefault("thread", "web-" + uuid.uuid4().hex[:8])
ss.setdefault("messages", [])
ss.setdefault("last_audio", None)
ss.setdefault("status", {})

with st.sidebar:
    st.header("🏦 Horizon Bank")
    st.caption("Practice project. All customers and data are fictional.")
    speak_all = st.toggle("🔊 Speak every reply", value=False)
    st.divider()
    st.write(f"Conversation: `{ss.thread}`")
    st.write("Verified: " + ("✅ yes" if ss.status.get("verified") else "❌ no"))
    if ss.status.get("case_id"):
        st.write(f"With agent: `{ss.status['case_id']}`")
    if st.button("🆕 New conversation"):
        for k in ("thread", "messages", "last_audio", "status"):
            ss.pop(k)
        st.rerun()
    with st.expander("Demo customers"):
        st.code("C1001, 1985-03-12, 1001\nC1002, 1990-07-25, 1002")

st.title("Horizon Bank Assistant")

for m in ss.messages:
    with st.chat_message(m["role"], avatar=m.get("avatar")):
        st.write(m["text"])
        if m.get("audio"):
            st.audio(m["audio"], format="audio/mp3")
        if m.get("meta"):
            st.caption(m["meta"])


def type_out(text):
    """Show the reply word by word."""
    for word in text.split(" "):
        yield word + " "
        time.sleep(0.02)


def handle(user_text, voice_ms=None):
    ss.messages.append({"role": "user", "text": user_text,
                        "meta": f"🎙️ heard in {voice_ms/1000:.1f}s" if voice_ms else None})
    with st.chat_message("user"):
        st.write(user_text)
    with st.chat_message("assistant", avatar="🏦"):
        t0 = time.perf_counter()
        with st.status("Working on it...", expanded=True) as box:
            result = None
            for ev in chat_stream(user_text, ss.thread, "voice" if voice_ms is not None else "chat"):        # each step appears as soon as it finishes
                if ev["type"] == "step":
                    tools = f"  ·  tools: {', '.join(ev['tools'])}" if ev["tools"] else ""
                    st.write(STEP_LABEL.get(ev["node"], ev["node"]) + tools)
                else:
                    result = ev
            box.update(label="Done", state="complete", expanded=False)
        brain_ms = round((time.perf_counter() - t0) * 1000)
        st.write_stream(type_out(result["reply"]))
        m = result.get("metrics", {})
        audio, meta = None, (f"route: {' > '.join(result['route'])}  ·  🧠 {brain_ms/1000:.1f}s  ·  "
                             f"{m.get('tokens', 0)} tokens  ·  ${m.get('cost_usd', 0):.4f}")
        if voice_ms is not None or speak_all:
            audio, tts_ms = text_to_speech(result["reply"])
            st.audio(audio, format="audio/mp3", autoplay=True)
            total = (voice_ms or 0) + brain_ms + tts_ms
            meta += f"  ·  🔊 {tts_ms/1000:.1f}s  ·  total {total/1000:.1f}s"
        st.caption(meta)
    ss.status = {"verified": result["verified"], "case_id": result.get("case_id")}
    ss.messages.append({"role": "assistant", "avatar": "🏦", "text": result["reply"], "audio": audio, "meta": meta})


# Agent replies can arrive while the customer is waiting
if ss.status.get("case_id"):
    if st.button("🔄 Check for agent messages"):
        new = handoff.pending_agent_messages(ss.status["case_id"])
        for m in new:
            ss.messages.append({"role": "assistant", "avatar": "🎧", "text": f"Agent: {m['text']}"})
        if not new:
            st.toast("No new messages yet")
        st.rerun()

voice = st.audio_input("🎙️ Or speak to us")
if voice is not None:
    data = voice.getvalue()
    digest = hashlib.md5(data).hexdigest()
    if digest != ss.last_audio:                     # Streamlit reruns: process each recording once
        ss.last_audio = digest
        heard, stt_ms = speech_to_text(data)
        if len(heard.split()) < 2:
            st.warning(f"I only heard \"{heard}\". Please try again, a little closer to the mic.")
        else:
            handle(heard, voice_ms=stt_ms)

typed = st.chat_input("Type your message")
if typed:
    handle(typed)

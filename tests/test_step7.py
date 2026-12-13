"""Steps 7 + 8 checks: live step streaming, voice in and out, spoken identity details.
The bank service must be running.  Run:  python tests/test_step7.py
"""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.voice import normalize_spoken, speech_to_text, text_to_speech  # noqa: E402
from orchestrator.graph import chat_stream  # noqa: E402

results = []


def check(name, ok, info=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"\n      {info}" if info else ""))


print("--- Part A: spoken identity details (no AI) ---")
cases = {"See 1001, 12th March 1985, 1001": "C1001, 1985-03-12, 1001",
         "c-1002 born July 25, 1990, phone 1002": "C1002 born 1990-07-25, phone 1002",
         "C 1001 1985 03 12 1001": "C1001 1985-03-12 1001"}
for spoken, typed in cases.items():
    out = normalize_spoken(spoken)
    check(f"'{spoken}'", out == typed, f"-> {out}")

print("\n--- Part B: live streaming of steps ---")
events = list(chat_stream("What is the fee for a replacement debit card?", "t7-" + uuid.uuid4().hex[:6]))
steps = [e["node"] for e in events if e["type"] == "step"]
final = events[-1]
check("4. steps arrive one by one, then the final answer", steps[:1] == ["intake"] and "knowledge" in steps
      and final["type"] == "done" and "50" in final["reply"], f"steps: {' > '.join(steps)}")

print("\n--- Part C: voice round trip (real speech models) ---")
audio, tts_ms = text_to_speech("What is the fee for a replacement debit card?")
heard, stt_ms = speech_to_text(audio)
check("5. speech -> text", "replacement" in heard.lower() and "debit" in heard.lower(),
      f"heard: '{heard}'  (text-to-speech {tts_ms} ms, speech-to-text {stt_ms} ms)")

t = "v-" + uuid.uuid4().hex[:6]
audio, _ = text_to_speech("My customer ID is C 1001, date of birth 12th March 1985, phone ending 1001.")
heard, _ = speech_to_text(audio)
final = [e for e in chat_stream(heard, t)][-1]
check("6. spoken identity details verify the customer", final["verified"], f"heard: '{heard}'")

print(f"\n{sum(results)}/{len(results)} checks passed")

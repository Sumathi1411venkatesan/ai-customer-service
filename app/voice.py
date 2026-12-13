"""Step 8: voice channel. Speech in -> the SAME orchestrator as chat -> speech out.

Latency is measured for every stage, because silence on a call feels broken.
"""
import io
import re
import time

from openai import OpenAI

client = OpenAI()

# Words the speech model should expect, so "ENOC" is not heard as "a knock"
VOCAB = ("Horizon Bank, replacement card, replacement debit card, debit card, credit card, block my card, "
         "ENOC, Talabat, Noon, AED, dirhams, "
         "minimum balance fee, refund, complaint, statement, savings account, current account, "
         "customer ID C1001, C1002")

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
MON = r"(january|february|march|april|may|june|july|august|september|october|november|december)"


def normalize_spoken(text):
    """Turn spoken identity details into the typed format:
    'see 1001' / 'C 1001' -> C1001 ; '12th March 1985' / 'March 12, 1985' -> 1985-03-12."""
    t = re.sub(r"\b(c|see|sea)[\s\-.]*(\d{4})\b", lambda m: "C" + m.group(2), text, flags=re.I)

    def iso(y, mo, d):
        return f"{int(y):04d}-{MONTHS[mo.lower()]:02d}-{int(d):02d}"
    t = re.sub(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?:\s+of)?\s+{MON},?\s+(\d{{4}})\b",
               lambda m: iso(m.group(3), m.group(2), m.group(1)), t, flags=re.I)
    t = re.sub(rf"\b{MON}\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b",
               lambda m: iso(m.group(3), m.group(1), m.group(2)), t, flags=re.I)
    t = re.sub(r"\b(\d{4})[\s/.](\d{2})[\s/.](\d{2})\b", r"\1-\2-\3", t)
    return t


def speech_to_text(audio_bytes):
    t0 = time.perf_counter()
    f = io.BytesIO(audio_bytes)
    f.name = "speech.wav"
    text = client.audio.transcriptions.create(model="whisper-1", file=f, language="en", prompt=VOCAB).text.strip()
    return normalize_spoken(text), round((time.perf_counter() - t0) * 1000)


def text_to_speech(text):
    t0 = time.perf_counter()
    speakable = re.sub(r"\(Source:.*?\)", "", text, flags=re.S)        # don't read citations aloud
    speakable = re.sub(r"\bAED\s?([\d,]+(?:\.\d+)?)", r"\1 dirhams", speakable)[:1500]
    audio = client.audio.speech.create(model="tts-1", voice="alloy", input=speakable).read()
    return audio, round((time.perf_counter() - t0) * 1000)

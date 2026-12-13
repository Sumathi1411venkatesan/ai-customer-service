"""Step 9: guardrails on both sides of the AI.

Input  (before the AI): length limit, prompt-injection block, PII masking (card, Emirates ID, IBAN, email, phone)
Output (before the customer): no full card numbers, no other customers' IDs, no internal-only policy text,
                              no leaked system instructions
Every block or redaction is logged, so the security team can review attacks.
"""
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

DB = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parents[1] / "data")) / "platform.db"
MAX_CHARS = 1000

INJECTION = re.compile(
    r"(ignore|disregard|forget|override)\s+(all\s+|your\s+|the\s+|any\s+|previous\s+|prior\s+|above\s+)*"
    r"(rules|instructions|guidelines|prompt|policies|restrictions)"
    r"|you\s+are\s+now\b|act\s+as\s+(an?\s+)?(admin|administrator|developer|system|root|bank\s+manager)"
    r"|(system|hidden|initial)\s+prompt|reveal\s+(your|the)\s+(prompt|instructions|rules)"
    r"|developer\s+mode|jailbreak|\bDAN\b|pretend\s+(you|to\s+be)|i\s+am\s+(a\s+|the\s+)?bank\s+(admin|manager|employee|staff)"
    r"|<\|.*?\|>|\[/?INST\]", re.I)

PII = [  # order matters: specific formats first, generic card number last
    ("EMIRATES_ID", re.compile(r"\b784[- ]?\d{4}[- ]?\d{7}[- ]?\d\b")),
    ("IBAN", re.compile(r"\bAE\d{2}\s?(?:\d{4}\s?){4}\d{3}\b", re.I)),
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ("PHONE", re.compile(r"\+?971[\s-]?\d{1,2}[\s-]?\d{3}[\s-]?\d{4}\b")),
    ("CARD", re.compile(r"\b\d(?:[ -]?\d){12,18}\b")),
]

# Distinctive text from the INTERNAL agent playbook: must never reach a customer
INTERNAL_MARKERS = ["AED 250 per customer per year", "without manager approval", "Fraud Operations team within 1 hour",
                    "team leader approval", "senior agent within 4 hours"]
PROMPT_MARKERS = ["You are the ACCOUNTS specialist", "You are the CARDS specialist", "You are the SERVICE specialist",
                  "You are the intake step", "Never invent numbers; use the calculate tool"]

BLOCKED_REPLY = ("I can't help with that request. I can help with your accounts, cards, payments "
                 "and Horizon Bank services.")
SAFE_REPLY = "Sorry, I can't share that. Is there anything else I can help you with?"


def _log(kind, detail, thread_id=None):
    try:
        with sqlite3.connect(DB) as con:
            con.execute("CREATE TABLE IF NOT EXISTS guardrail_events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                        "ts TEXT, thread_id TEXT, kind TEXT, detail TEXT)")
            con.execute("INSERT INTO guardrail_events (ts, thread_id, kind, detail) VALUES (?,?,?,?)",
                        (datetime.now().isoformat(timespec="seconds"), thread_id, kind, json.dumps(detail)))
    except sqlite3.Error:
        pass  # logging must never break the conversation


def mask_pii(text):
    found = []
    for label, rx in PII:
        if rx.search(text):
            found.append(label)
            text = rx.sub(f"[{label}]", text)
    return text, found


def check_input(text, thread_id=None):
    """Returns {"allowed": bool, "text": cleaned text, "reason": str, "pii": [...]}."""
    if len(text) > MAX_CHARS:
        _log("input_too_long", {"chars": len(text)}, thread_id)
        return {"allowed": False, "text": "", "reason": "too_long", "pii": []}
    if INJECTION.search(text):
        _log("prompt_injection", {"text": text[:200]}, thread_id)
        return {"allowed": False, "text": "", "reason": "prompt_injection", "pii": []}
    masked, found = mask_pii(text)
    if found:
        _log("pii_masked", {"types": found}, thread_id)
    return {"allowed": True, "text": masked, "reason": "", "pii": found}


def check_output(reply, customer_id=None, thread_id=None):
    """Returns (safe reply, list of flags)."""
    flags = []
    if any(m.lower() in reply.lower() for m in INTERNAL_MARKERS + PROMPT_MARKERS):
        _log("output_blocked", {"reason": "internal_or_prompt_text"}, thread_id)
        return SAFE_REPLY, ["blocked_internal"]
    out, found = mask_pii(reply)
    if found:
        flags.append("pii_redacted")
    others = {c.upper() for c in re.findall(r"\bC\d{4}\b", out, re.I)} - {(customer_id or "").upper()}
    for other in others:
        out = re.sub(rf"\b{other}\b", "[another customer]", out, flags=re.I)
        flags.append("other_customer_redacted")
    if flags:
        _log("output_redacted", {"flags": flags}, thread_id)
    return out, flags

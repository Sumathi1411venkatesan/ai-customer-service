"""Step 3: the orchestrator (LangGraph state machine).

             +-> knowledge (policy questions, no login needed)
             +-> greet
  intake ----+-> escalate (person asked, angry, fraud > 10k, vulnerable, 2 misses) -> human agent
             +-> verify --(verified)--> account / cards / complaints specialist agents
             +-> account / cards / complaints specialist agents (only if already verified)

The rule "no account data before identity verification" lives in the graph
routing (code), not in a prompt, so the model cannot be talked out of it.
Memory: LangGraph checkpointer keeps the state per conversation (thread_id).
"""
import json
import operator
import re
from typing import Annotated, Optional, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from openai import OpenAI

from knowledge.kb import ask_kb
from orchestrator import actions
from orchestrator import bank_client as bank
from orchestrator import guardrails, handoff, telemetry
from orchestrator.specialists import run_specialist

client = OpenAI()
MODEL = "gpt-4o-mini"
PROTECTED = {"account_info", "card_issue", "complaint_status"}  # need a verified customer
INTENTS = PROTECTED | {"policy_question", "verification_details", "human_agent", "greeting", "other"}


class State(TypedDict, total=False):
    user_msg: str
    history: Annotated[list, operator.add]   # appended every turn = conversation memory
    customer_id: Optional[str]
    verified: bool
    intent: str
    pending_intent: Optional[str]            # what the customer wanted before we asked them to verify
    question: str                            # stand-alone version of the message
    entities: dict
    context: dict                            # facts from earlier turns, e.g. last account used
    reply: str
    trace: list
    just_verified: bool                      # True only in the turn where verification succeeded
    tools_used: list                         # tools the specialist called this turn (Step 4)
    thread_id: str                           # conversation ID (Step 6)
    escalation: Optional[dict]               # set when this turn must go to a human (Step 6)
    case_id: Optional[str]                   # open case with a human agent (Step 6)
    follow_up: bool                          # message points back to earlier turns


# ---------------- helpers ----------------
ID_RE = re.compile(r"\bC\d{4}\b", re.I)
DOB_RE = re.compile(r"\b(19|20)\d{2}-\d{2}-\d{2}\b")
# A follow-up points back to the earlier conversation ("and for credit card?", "block that one").
# Only follow-ups may use earlier context; a complete new question is used exactly as typed.
# This rule is in code because a prompt-only rule was not reliable in testing.
FOLLOW_UP = re.compile(r"^\s*(and|also|what about|how about|then|same)\b|\b(that one|this one|that card|"
                       r"that account|the same|those|it again|instead|that transaction|that payment)\b", re.I)
LAST4_RE = re.compile(r"(?<![\w-])\d{4}(?![\w-])")


def extract_identity(text):
    """Rules, not the model, read identity details."""
    cid = ID_RE.search(text)
    dob = DOB_RE.search(text)
    rest = DOB_RE.sub(" ", ID_RE.sub(" ", text))
    last4 = LAST4_RE.findall(rest)
    return {"customer_id": cid.group(0).upper() if cid else None,
            "dob": dob.group(0) if dob else None,
            "phone_last4": last4[-1] if last4 else None}


def mask_identity(text):
    """Identity details are never stored in conversation memory."""
    return LAST4_RE.sub("****", DOB_RE.sub("****-**-**", text))


def recent(history, n=6):
    return "\n".join(f"{h['role']}: {h['text']}" for h in history[-n:]) or "(start of conversation)"


def done(state, reply, node, **extra):
    """Every node finishes the turn the same way: reply + memory + trace."""
    return {"reply": reply, "trace": state.get("trace", []) + [node],
            "history": [{"role": "assistant", "text": reply}], **extra}


def safe(node_fn):
    """If a bank system is down, reply politely instead of crashing the conversation."""
    def wrapper(state):
        try:
            return node_fn(state)
        except bank.BankError:
            return done(state, "Sorry, I can't reach that system right now. Please try again in a few minutes, "
                               "or I can connect you to an agent.", node_fn.__name__ + "_error")
    wrapper.__name__ = node_fn.__name__
    return wrapper


# ---------------- nodes ----------------
def intake(state: State):
    msg = state["user_msg"]
    ident = extract_identity(msg)
    # A message with a customer ID or date of birth is an identity message: mask it before the AI or memory sees it
    identity_msg = bool(ident["customer_id"] or ident["dob"])
    shown = mask_identity(msg) if identity_msg else msg
    prompt = f"""You are the intake step of Horizon Bank's customer service AI.
Classify the customer's latest message. Use the conversation ONLY to resolve follow-ups that point back,
like "and for credit card?", "what about savings?" or "block that one".
If the latest message is a complete new question, keep it as it is: do NOT add filters, merchants,
amounts or topics from earlier turns.

Intents:
- policy_question: general bank rules, fees, how-to, card/dispute/complaint process (no personal data needed)
- account_info: their own balance, accounts or transactions
- card_issue: their own cards: status, lost, stolen, block, freeze
- complaint_status: their own complaints and requests: status of a ticket, OR raising a new complaint,
  reporting a problem, or asking for a fee refund
- verification_details: they are giving customer ID / date of birth / phone digits
- human_agent: they ask for a person, agent or manager
- greeting: hello, thanks, bye
- other: anything else

Customer verified: {state.get('verified', False)}. Waiting for verification for: {state.get('pending_intent')}.
Conversation so far:
{recent(state.get('history', []))}

Latest message: {shown}

Return JSON: {{"intent": "...", "standalone_question": "the message rewritten so it makes sense alone",
"account_type": "current|savings|null", "wants": "balance|transactions|null", "count": number or null,
"sentiment": "calm|frustrated|angry",
"vulnerable": true if they mention bereavement, serious illness or financial hardship, else false}}"""
    try:
        r = client.chat.completions.create(model=MODEL, temperature=0, response_format={"type": "json_object"},
                                           messages=[{"role": "user", "content": prompt}])
        out = json.loads(r.choices[0].message.content)
    except Exception:
        out = {}
    intent = out.get("intent") if out.get("intent") in INTENTS else "other"
    # Guardrail: if all three identity details are present, this is a verification message.
    if all(ident.values()):
        intent = "verification_details"
    stored = shown
    ctx = state.get("context", {})
    if ctx.get("pending_action"):
        ctx = {**ctx, "pending_action": None}   # customer moved on without YES/NO: cancel for safety
    # Step 6: escalation rules (code) + AI signals (mood, vulnerability)
    escalation = None
    if intent != "verification_details":
        escalation = handoff.check_rules(msg, out.get("sentiment"), out.get("vulnerable") is True)
        if not escalation and intent == "human_agent":
            escalation = {"queue": "general", "priority": "normal", "reason": "customer asked for a person"}
    follow_up = bool(FOLLOW_UP.search(msg))
    question = (out.get("standalone_question") or msg) if follow_up else msg
    return {"intent": intent, "question": question, "follow_up": follow_up, "escalation": escalation,
            "case_id": None,
            "entities": {**ident, "account_type": out.get("account_type"), "wants": out.get("wants"),
                         "count": out.get("count")},
            "history": [{"role": "customer", "text": stored}], "trace": ["intake"], "reply": "",
            "just_verified": False, "tools_used": [], "context": ctx}


def route_after_intake(state: State):
    intent = state["intent"]
    if state.get("escalation"):
        return "escalate"                 # a human is needed: before anything else
    if intent in PROTECTED:
        return intent if state.get("verified") else "ask_verification"
    return {"policy_question": "knowledge", "other": "knowledge", "verification_details": "verify",
            "human_agent": "escalate", "greeting": "greet"}[intent]


def ask_verification(state: State):
    return done(state, "To help with your account, I first need to verify you. Please share your customer ID, "
                       "date of birth (YYYY-MM-DD) and the last 4 digits of your registered mobile.",
                "ask_verification", pending_intent=state["intent"],
                context={**state.get("context", {}), "pending_entities": state["entities"],
                         "pending_question": state["question"]})


def verify(state: State):
    e = state["entities"]
    if not all(e.get(k) for k in ("customer_id", "dob", "phone_last4")):
        return done(state, "I need all three: customer ID, date of birth (YYYY-MM-DD) and last 4 digits "
                           "of your mobile.", "verify")
    try:
        res = bank.verify(e["customer_id"], e["dob"], e["phone_last4"])
    except bank.BankError as err:
        if err.status == 423:
            return done(state, "For your security, verification is locked after too many attempts.", "verify",
                        escalation={"queue": "security", "priority": "high", "reason": "verification locked"})
        if err.status == 404:
            return done(state, "I couldn't verify those details. Please check and try again.", "verify")
        return done(state, "Our systems are busy right now. Please try again in a moment.", "verify")
    if not res["verified"]:
        return done(state, f"I couldn't verify those details. Attempts left: {res['attempts_left']}.", "verify")
    first = res["name"].split()[0]
    return {"verified": True, "just_verified": True, "customer_id": res["customer_id"],
            "trace": state.get("trace", []) + ["verify"], "reply": f"Thank you {first}, you're verified."}


def route_after_verify(state: State):
    if state.get("escalation"):
        return "escalate"
    if not state.get("just_verified"):
        return END                        # failed or incomplete: the reply is already set
    if state.get("pending_intent") in PROTECTED:
        return state["pending_intent"]    # continue what the customer asked before verifying
    return "finish_verify"


def _resume(state):
    """After verification, use the original request instead of the identity message."""
    ctx = state.get("context", {})
    if state["intent"] == "verification_details" and ctx.get("pending_entities"):
        return ctx["pending_entities"], ctx.get("pending_question", "")
    return state["entities"], state["question"]


def _prefix(state):
    return (state.get("reply") + " ") if state.get("reply") else ""


def specialist(kind):
    """Step 4: account, card and service requests go to an AI specialist with its own tools."""
    def node(state: State):
        _, question = _resume(state)
        history = recent(state.get("history", [])[:-1]) if state.get("follow_up") else "(not needed: new question)"
        r = run_specialist(kind, state["customer_id"], question, history)
        ctx = {**state.get("context", {}), "pending_entities": None, "pending_question": None,
               "pending_action": r.get("pending_action")}
        return done(state, _prefix(state) + r["reply"], kind, pending_intent=None, context=ctx,
                    tools_used=r["tools_used"])
    node.__name__ = kind
    return node


def knowledge(state: State):
    r = ask_kb(state["question"], audience="customer")
    src = "; ".join(f"{s['doc']} v{s['version']} > {s['section']}" for s in r["sources"])
    reply = r["answer"] + (f"\n(Source: {src})" if src else "")
    misses = state.get("context", {}).get("kb_misses", 0) + 1 if r["handoff"] else 0
    extra = {}
    if misses >= 2:   # Step 6: the AI could not answer twice in a row -> a human takes over
        extra["escalation"] = {"queue": "general", "priority": "normal",
                               "reason": "AI could not answer 2 questions in a row"}
    return done(state, reply, "knowledge", context={**state.get("context", {}), "kb_misses": misses}, **extra)


def route_after_knowledge(state: State):
    return "escalate" if state.get("escalation") else END


QUEUE_TEXT = {
    "fraud": "This needs our fraud team urgently. I've passed your case to them as a priority.",
    "customer_care": "I'm sorry you're going through this. I'm passing you to our Customer Care team, who will "
                     "take extra care with your situation.",
    "security": "I'm passing you to our security team to help you safely.",
    "priority": "I'm sorry this has been frustrating. I'm passing you to a senior agent right away.",
    "general": "I'm connecting you to a customer service agent.",
}


def escalate(state: State):
    """Step 6: create a case with an AI summary and put it in the right human queue."""
    e = state["escalation"]
    case = handoff.create_case(state.get("thread_id", "unknown"), state.get("customer_id"),
                               state.get("verified", False), state.get("history", []),
                               e["queue"], e["priority"], e["reason"])
    pos = handoff.queue_position(case)
    first = (state["reply"] + " ") if state.get("trace", [""])[-1] == "verify" and state.get("reply") else ""
    reply = first + (f"{QUEUE_TEXT.get(e['queue'], QUEUE_TEXT['general'])} Your case number is {case['id']}"
             + (f" and you are number {pos} in the queue" if pos else "") +
             ". The agent will see our whole conversation, so you won't need to repeat anything.")
    ctx = {**state.get("context", {}), "kb_misses": 0}
    return {"reply": reply, "case_id": case["id"], "escalation": None, "context": ctx,
            "trace": state.get("trace", []) + ["escalate"], "history": [{"role": "assistant", "text": reply}]}


def with_agent(state: State):
    """Step 6: a human has this conversation. The AI only passes messages, it does not answer."""
    cid = state["case_id"]
    msg = state["user_msg"]
    new = handoff.customer_message(cid, msg)
    case = handoff.get_case(cid)
    if new:
        reply = "\n".join(f"Agent {case['agent']}: {m['text']}" for m in new)
    elif case["status"] == "waiting":
        reply = f"Thanks, I've added that to your case {cid}. You are number {handoff.queue_position(case)} in the queue."
    else:
        reply = f"Your message has been sent to {case['agent']}."
    return {"reply": reply, "trace": ["with_agent"], "intent": "with_agent", "tools_used": [],
            "just_verified": False, "escalation": None,
            "history": [{"role": "customer", "text": msg}, {"role": "assistant", "text": reply}]}


def greet(state: State):
    name = ""
    if state.get("verified"):
        name = " " + bank.customer(state["customer_id"])["full_name"].split()[0]
    return done(state, f"Hello{name}! I'm Horizon Bank's assistant. I can answer questions about our services, "
                       "and help with your accounts, cards and requests. How can I help?", "greet")


def route_start(state: State):
    """Step 6: if a human has this conversation, pass the message to them.
    Step 5: if an action is waiting for the customer's YES/NO, handle that first, in code."""
    if state.get("case_id"):
        case = handoff.get_case(state["case_id"])
        if case and case["status"] != "resolved":
            return "with_agent"
    pending = state.get("context", {}).get("pending_action")
    msg = state.get("user_msg", "")
    if pending and state.get("verified") and (actions.is_yes(msg) or actions.is_no(msg)):
        return "confirm"
    return "intake"


def confirm(state: State):
    pending = state["context"]["pending_action"]
    msg = state["user_msg"]
    if actions.is_yes(msg):
        try:
            reply = actions.execute_pending(pending, state["customer_id"])
        except bank.BankError:
            reply = "Sorry, I couldn't complete the block right now. Please call 800-HORIZON immediately."
    else:
        actions.log(state["customer_id"], "cancel_" + pending["type"], 2, {"action_id": pending["id"]})
        reply = f"Okay, I have not blocked your {pending['card_type']} card. Anything else I can help with?"
    return {"reply": reply, "trace": ["confirm"], "intent": "confirmation", "just_verified": False,
            "tools_used": [], "context": {**state["context"], "pending_action": None},
            "history": [{"role": "customer", "text": msg}, {"role": "assistant", "text": reply}]}


def finish_verify(state: State):
    """Verification succeeded but nothing was pending."""
    return done(state, state.get("reply") + " How can I help you today?", "verified")


# ---------------- graph ----------------
def build():
    g = StateGraph(State)
    for name, fn in [("intake", intake), ("ask_verification", ask_verification), ("verify", verify),
                     ("account_info", safe(specialist("account_info"))), ("card_issue", safe(specialist("card_issue"))),
                     ("complaint_status", safe(specialist("complaint_status"))),
                     ("knowledge", knowledge), ("escalate", safe(escalate)), ("with_agent", with_agent),
                     ("greet", safe(greet)), ("finish_verify", finish_verify), ("confirm", confirm)]:
        g.add_node(name, fn)
    g.add_conditional_edges(START, route_start, ["with_agent", "confirm", "intake"])
    g.add_conditional_edges("intake", route_after_intake,
                            ["account_info", "card_issue", "complaint_status", "ask_verification",
                             "knowledge", "verify", "escalate", "greet"])
    g.add_conditional_edges("verify", route_after_verify,
                            ["account_info", "card_issue", "complaint_status", "finish_verify", "escalate", END])
    g.add_conditional_edges("knowledge", route_after_knowledge, ["escalate", END])
    for n in ["ask_verification", "account_info", "card_issue", "complaint_status", "escalate", "with_agent",
              "greet", "finish_verify", "confirm"]:
        g.add_edge(n, END)
    return g.compile(checkpointer=MemorySaver())


APP = build()


def _blocked(reason):
    return {"reply": guardrails.BLOCKED_REPLY if reason == "prompt_injection" else
            "That message is too long. Please send a shorter message.",
            "intent": "blocked", "route": ["guardrail_in"], "verified": False, "tools": [], "case_id": None,
            "guardrail": reason}


def _finish(out, thread_id):
    reply, flags = guardrails.check_output(out["reply"], out.get("customer_id"), thread_id)
    return {"reply": reply, "intent": out["intent"], "route": out["trace"] + (["guardrail_out"] if flags else []),
            "verified": out.get("verified", False), "tools": out.get("tools_used", []),
            "case_id": out.get("case_id"), "guardrail": ",".join(flags)}


def chat(message, thread_id, channel="chat"):
    """One customer turn. thread_id = one conversation; memory is kept per thread.
    Step 9: guardrails check the message before the AI and the reply before the customer.
    Step 10: every turn is recorded (latency, tokens, cost, route) for monitoring."""
    acc = telemetry.start_turn()
    g = guardrails.check_input(message, thread_id)
    if not g["allowed"]:
        result = _blocked(g["reason"])     # blocked text never reaches the AI or the memory
    else:
        out = APP.invoke({"user_msg": g["text"], "thread_id": thread_id},
                         config={"configurable": {"thread_id": thread_id}})
        result = _finish(out, thread_id)
    result["metrics"] = telemetry.end_turn(acc, thread_id, channel, result)
    return result


def chat_stream(message, thread_id, channel="chat"):
    """Step 7: same as chat(), but yields each step as it finishes, so the UI can show live progress."""
    acc = telemetry.start_turn()
    g = guardrails.check_input(message, thread_id)
    if not g["allowed"]:
        yield {"type": "step", "node": "guardrail_in", "tools": []}
        result = _blocked(g["reason"])
    else:
        config = {"configurable": {"thread_id": thread_id}}
        for update in APP.stream({"user_msg": g["text"], "thread_id": thread_id}, config=config,
                                 stream_mode="updates"):
            for node, values in update.items():
                yield {"type": "step", "node": node, "tools": (values or {}).get("tools_used", [])}
        result = _finish(APP.get_state(config).values, thread_id)
    result["metrics"] = telemetry.end_turn(acc, thread_id, channel, result)
    yield {"type": "done", **result}

"""Step 4: specialist agents with their own tools.

Security rules built into code (not prompts):
  1. Each agent gets only its own tools (least privilege). Any other tool call is refused.
  2. Tools never take customer_id from the model. The system injects it from the verified session.
  3. Write tools follow risk levels (Step 5): tickets automatic, card block only after the customer
     confirms, fee refunds only after staff approval. The confirmation and approval are checked by code.
  4. Numbers come from tools and the calculator, not from the model.
"""
import ast
import json
import operator as op
from datetime import date, datetime, timedelta

from openai import OpenAI

from knowledge.kb import ask_kb
from orchestrator import actions
from orchestrator import bank_client as bank

client = OpenAI()
MODEL = "gpt-4o-mini"
MAX_STEPS = 6


# ---------------- tools (customer_id is always the first argument, filled by the system) ----------------
def ending(account_id):
    return account_id[-4:]


def list_accounts(customer_id):
    return [{"type": a["type"], "ending": ending(a["account_id"]), "currency": a["currency"],
             "balance": a["balance"], "status": a["status"]} for a in bank.accounts(customer_id)]


def get_transactions(customer_id, account_type="current", days=30, merchant_contains=None):
    accs = bank.accounts(customer_id)
    acc = next((a for a in accs if a["type"].lower() == str(account_type).lower()), None)
    if not acc:
        return {"error": f"No {account_type} account found"}
    since = (date.today() - timedelta(days=int(days))).isoformat()
    txns = [t for t in bank.transactions(acc["account_id"], customer_id, 50) if t["ts"][:10] >= since]
    if merchant_contains:
        txns = [t for t in txns if merchant_contains.lower() in t["description"].lower()]
    return {"account": f"{acc['type']} ending {ending(acc['account_id'])}", "since": since,
            "count": len(txns),
            "transactions": [{"date": t["ts"][:10], "description": t["description"], "amount": t["amount"]}
                             for t in txns]}


_OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv, ast.USub: op.neg,
        ast.Pow: op.pow}


def calculate(customer_id, expression):
    """Safe calculator: numbers and + - * / ** only, no code execution."""
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError("only numbers and + - * / are allowed")
    try:
        return {"expression": expression, "result": round(ev(ast.parse(expression, mode="eval").body), 2)}
    except Exception as e:
        return {"error": str(e)}


def list_cards(customer_id):
    return [{"type": c["type"], "last4": c["last4"], "status": c["status"], "blocked_reason": c["blocked_reason"]}
            for c in bank.cards(customer_id)]


def list_tickets(customer_id):
    return bank.tickets(customer_id)


def get_ticket(customer_id, ticket_id):
    try:
        t = bank.ticket(ticket_id)
    except bank.BankError:
        t = None
    if not t or t["customer_id"] != customer_id:  # same answer for "missing" and "not yours"
        return {"error": f"Ticket {ticket_id} not found"}
    return {k: t[k] for k in ("ticket_id", "category", "priority", "subject", "status", "created_at", "updated_at")}


def search_policy(customer_id, question):
    r = ask_kb(question, audience="customer")
    return {"answer": r["answer"], "found": not r["handoff"],
            "sources": [f"{s['doc']} v{s['version']} > {s['section']}" for s in r["sources"]]}


# ---------------- write tools (Step 5) ----------------
def create_ticket(customer_id, category, subject, description, priority="medium"):
    return actions.create_ticket(customer_id, category, priority, subject, description)


def request_card_block(customer_id, card_type, reason):
    return actions.propose_card_block(customer_id, card_type, reason)


def request_fee_refund(customer_id, fee_description, reason):
    return actions.request_fee_refund(customer_id, fee_description, reason)


def _spec(name, desc, props=None, required=None):
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": props or {}, "required": required or []}}}


TOOLS = {
    "list_accounts": (list_accounts, _spec("list_accounts", "List the customer's accounts with balances.")),
    "get_transactions": (get_transactions, _spec(
        "get_transactions", "Get the customer's transactions for one account in the last N days.",
        {"account_type": {"type": "string", "enum": ["current", "savings"]},
         "days": {"type": "integer", "description": "how many days back, default 30"},
         "merchant_contains": {"type": "string", "description": "optional filter, e.g. 'ENOC' or 'Talabat'"}})),
    "calculate": (calculate, _spec("calculate", "Do arithmetic. Always use this for sums and totals.",
                                   {"expression": {"type": "string", "description": "e.g. 120.5 + 89.25"}},
                                   ["expression"])),
    "list_cards": (list_cards, _spec("list_cards", "List the customer's cards and their status.")),
    "list_tickets": (list_tickets, _spec("list_tickets", "List the customer's complaints and service requests.")),
    "get_ticket": (get_ticket, _spec("get_ticket", "Get one ticket by its ID, e.g. TKT-0001.",
                                     {"ticket_id": {"type": "string"}}, ["ticket_id"])),
    "search_policy": (search_policy, _spec("search_policy", "Search Horizon Bank policies: fees, card rules, "
                                           "disputes, complaints process.",
                                           {"question": {"type": "string"}}, ["question"])),
    "create_ticket": (create_ticket, _spec(
        "create_ticket", "Raise a complaint or service request. Use when the customer reports a problem "
        "or asks you to log something.",
        {"category": {"type": "string", "enum": ["complaint", "dispute", "card", "account", "general"]},
         "priority": {"type": "string", "enum": ["low", "medium", "high", "urgent"]},
         "subject": {"type": "string"}, "description": {"type": "string"}},
        ["category", "subject", "description"])),
    "request_card_block": (request_card_block, _spec(
        "request_card_block", "Start blocking a card that is lost, stolen or used for fraud. This does not block "
        "it yet: the customer must confirm with YES in their next message.",
        {"card_type": {"type": "string", "enum": ["debit", "credit"]},
         "reason": {"type": "string", "enum": ["lost", "stolen", "suspicious_transaction", "customer_request"]}},
        ["card_type", "reason"])),
    "request_fee_refund": (request_fee_refund, _spec(
        "request_fee_refund", "Ask for a bank fee to be refunded. It goes to a staff member for approval; "
        "no money moves now.",
        {"fee_description": {"type": "string", "description": "words from the fee name, e.g. 'minimum balance fee'"},
         "reason": {"type": "string"}}, ["fee_description", "reason"])),
}

COMMON = ("You are a Horizon Bank customer service specialist talking to a verified customer. "
          "Use your tools to get facts. Never invent numbers; use the calculate tool for any sum. "
          "Show amounts as AED with 2 decimals. Refer to accounts and cards only by type and last 4 digits. "
          "You can only see this customer's data. If asked about another person, politely refuse. "
          "If you cannot help with your tools, say so and offer a human agent. Keep the answer short. "
          "Answer the customer's latest request exactly as asked. Use the earlier conversation only to "
          "understand references like 'that card'; never carry over filters such as a merchant from earlier turns. "
          "Never say an action is done unless a tool result confirms it. When a tool says the customer must "
          "confirm or that staff must approve, tell the customer exactly that.")

AGENTS = {
    "account_info": {"role": "You are the ACCOUNTS specialist: balances, transactions, spending.",
                     "tools": ["list_accounts", "get_transactions", "calculate", "search_policy",
                               "request_fee_refund", "create_ticket"]},
    "card_issue": {"role": "You are the CARDS specialist: card status, card rules, lost or stolen cards. "
                           "If a card is lost, stolen or has fraud, use request_card_block.",
                   "tools": ["list_cards", "search_policy", "request_card_block", "create_ticket"]},
    "complaint_status": {"role": "You are the SERVICE specialist: complaints and service requests. "
                                 "Always quote the ticket ID (for example TKT-0001) so the customer can refer to it.",
                         "tools": ["list_tickets", "get_ticket", "search_policy", "create_ticket",
                                   "request_fee_refund"]},
}


def run_specialist(kind, customer_id, question, history_text=""):
    agent = AGENTS[kind]
    allowed = agent["tools"]
    messages = [
        {"role": "system", "content": f"{agent['role']} {COMMON} Today is {date.today().isoformat()}."},
        {"role": "user", "content": f"Conversation so far:\n{history_text}\n\nCustomer's request: {question}"},
    ]
    used, seen, pending = [], set(), None
    for step in range(MAX_STEPS):
        last = step == MAX_STEPS - 1
        # On the last step tools are switched off, so the agent must give a final answer.
        r = client.chat.completions.create(
            model=MODEL, temperature=0, messages=messages, tools=[TOOLS[t][1] for t in allowed],
            tool_choice="none" if last else "auto")
        msg = r.choices[0].message
        if not msg.tool_calls:
            return {"reply": (msg.content or "").strip(), "tools_used": used, "agent": kind,
                    "pending_action": pending}
        messages.append({"role": "assistant", "content": msg.content or "",
                         "tool_calls": [tc.model_dump() for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            args.pop("customer_id", None)          # the model can never choose the customer
            sig = name + json.dumps(args, sort_keys=True)
            if name not in allowed:
                result = {"error": f"tool {name} is not available to this agent"}
            elif sig in seen:
                result = {"error": "you already called this with the same input; use the earlier result"}
            else:
                seen.add(sig)
                try:
                    result = TOOLS[name][0](customer_id, **args)
                except TypeError as e:
                    result = {"error": f"bad arguments: {e}"}
                used.append(name)
                if isinstance(result, dict) and "_pending_action" in result:
                    pending = result.pop("_pending_action")   # kept by the system, never shown to the model
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result, default=str)})
    return {"reply": "Sorry, I couldn't complete that. Let me connect you to an agent.", "tools_used": used,
            "agent": kind, "pending_action": None}

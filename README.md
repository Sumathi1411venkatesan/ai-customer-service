# AI Customer Service Platform for a Bank

Practice portfolio project. "Horizon Bank", its customers, accounts and policies are **fictional**.
No real customer data is used anywhere.

Customers chat or speak in plain language. The AI verifies who they are, answers from approved bank
policies with sources, completes routine work (tickets, card block, SMS), sends money-related actions to
staff for approval, and hands complex or sensitive cases to a human with a summary. Everything is guarded,
tested, measured and deployable to OpenShift.

## Architecture

```
 Customer app (chat + voice)          Agent Desk (staff)           KPI dashboard
          |                                  |                           |
   Guardrails in: length, prompt injection, PII masking
          |
   Orchestrator (LangGraph state machine, memory per conversation)
     intake -> escalation rules -> identity gate -> specialist agents / knowledge base
          |              |                 |                   |
   Knowledge base   Human handoff     Specialists (tools,   Actions by risk level
   (versions,       (queues, AI       least privilege,      L1 auto: ticket, SMS
    audience,        summary, agent    customer ID from      L2 customer YES: card block
    hybrid search,   replies)          verified session)     L3 staff approval: fee refund
    rerank, cites)
          |
   Guardrails out: internal text, card numbers, other customers' IDs
          |
   Telemetry: latency, tokens, cost, route, escalation -> KPIs
          |
   Mock bank systems (FastAPI): core banking, CRM tickets, notifications (API key, idempotency, audit)
```

## Build steps

| Step | What | Key files |
|---|---|---|
| 1 | Mock bank systems: identity check with lockout, ownership checks, idempotency keys, audit log | `services/` |
| 2 | Knowledge base: version + effective date, audience filter, hybrid search (BM25 + vector, RRF), LLM rerank, confidence check, verified citations | `knowledge/` |
| 3 | Orchestrator (LangGraph): intake, identity gate in code, resume after verification, memory | `orchestrator/graph.py` |
| 4 | Specialist agents with tool calling, least privilege, safe calculator, loop guard | `orchestrator/specialists.py` |
| 5 | Business actions by risk level, approval queue, one refund per fee | `orchestrator/actions.py`, `approvals_cli.py` |
| 6 | Human handoff: escalation rules, team queues, AI summary, Agent Desk | `orchestrator/handoff.py`, `desk/` |
| 7-8 | Customer app: live agent steps, voice in/out, latency per stage | `app/` |
| 9 | Guardrails both sides + release evaluation (tests, LLM judge, red team, SHIP gate) | `orchestrator/guardrails.py`, `evaluation/` |
| 10 | Telemetry + KPI dashboard, Docker, OpenShift, CI | `orchestrator/telemetry.py`, `dashboard/`, `deploy/` |

## Run locally (Windows)

```
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env          (put your OpenAI key in .env; never commit it)
python data\seed_db.py
uvicorn services.main:app --port 8100 --reload            # terminal 1: bank systems
streamlit run app\customer_app.py --server.port 8502      # customer app
streamlit run desk\agent_desk.py                          # agent desk (8501)
streamlit run dashboard\kpi_dashboard.py --server.port 8503
```

Tests: `python tests\test_unit.py` (no AI), `python tests\test_stepN.py`, release gate: `python evaluation\run_eval.py`

## Run with Docker / OpenShift

- `docker compose up --build` -> customer :8502, desk :8501, dashboard :8503 (bank systems internal only)
- OpenShift: see `deploy/openshift/platform.yaml` (non-root, probes, limits, secret for the key, TLS routes,
  staff routes limited to the internal network)

## Design decisions and limits (honest)

- Security rules live in code, not prompts: identity gate, customer ID injection, YES confirmation, approvals,
  escalation rules, guardrails. The model can add caution, never remove it.
- Card block needs the customer's confirmation, not staff approval: waiting increases fraud risk.
  Money movements need staff approval.
- SQLite and in-memory conversation state keep the demo simple, so it runs as one pod. Production:
  PostgreSQL + Redis, separate deployments, autoscaling.
- The UI streams each agent step live and types out the reply; token-level streaming is a next step.
- Latency for account questions is several seconds (3-4 model calls). Next: faster intake model,
  parallel calls, caching.

## Bugs found by tests (kept as regression tests)

1. Memory carried a merchant filter into a new question (wrong "biggest payment"). A prompt rule fixed it
   only sometimes (the release evaluation caught it again), so the rule moved into code: only follow-up
   messages may use earlier context.
2. A refund request matched the earlier refund entry instead of the fee.
3. The same fee could be refunded twice -> one refund per fee rule.
4. Voice heard "replacement" as "repayment" -> the AI refused to guess; vocabulary hint added.

"""Step 1: mock bank systems as one FastAPI service.

Three systems, each under its own path (in a real bank these are separate):
  /core    core banking: identity check, accounts, transactions, cards
  /crm     CRM: tickets
  /notify  notifications: SMS / email (mock, only recorded)

Run:  uvicorn services.main:app --port 8100 --reload
Docs: http://localhost:8100/docs
"""
import logging
import os
import time
import uuid
from typing import Literal

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

from services import store

load_dotenv()
API_KEY = os.getenv("BANK_API_KEY", "dev-bank-key")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bank")

app = FastAPI(title="Horizon Bank - Mock Systems", version="1.0")

# ---------- Security: API key (shows an Authorize button in /docs) ----------
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def caller(key: str = Depends(api_key_header)):
    if key != API_KEY:
        raise HTTPException(401, "Invalid or missing X-API-Key")
    return "ai-platform"  # who is calling, written in the audit log


# ---------- Request ID + access log (no request bodies, so no PII in logs) ----------
@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
    request.state.request_id = rid
    start = time.perf_counter()
    response = await call_next(request)
    ms = (time.perf_counter() - start) * 1000
    response.headers["X-Request-ID"] = rid
    log.info("rid=%s %s %s -> %s %.0fms", rid, request.method, request.url.path, response.status_code, ms)
    return response


# ---------- Map business errors to HTTP codes in one place ----------
@app.exception_handler(store.NotFound)
async def _nf(request, exc):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(store.Conflict)
async def _cf(request, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(store.Locked)
async def _lk(request, exc):
    return JSONResponse(status_code=423, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def _ve(request, exc):
    return JSONResponse(status_code=422, content={"detail": str(exc)})


def rid(request: Request):
    return request.state.request_id


IdemKey = Header(..., alias="Idempotency-Key", min_length=8,
                 description="Unique key per action. Retrying with the same key never repeats the action.")


def idem_reply(response: Response, code, body, replayed):
    response.status_code = code
    response.headers["Idempotent-Replayed"] = "true" if replayed else "false"
    return body


@app.get("/health", tags=["ops"])
def health():
    return {"status": "ok", "db": store.DB_PATH.exists()}


@app.get("/audit", tags=["ops"])
def audit(limit: int = 20, who=Depends(caller)):
    return store.recent_audit(limit)


# =====================  CORE BANKING  =====================
core = APIRouter(prefix="/core", tags=["core banking"], dependencies=[Depends(caller)])


class VerifyIn(BaseModel):
    customer_id: str = Field(examples=["C1001"])
    dob: str = Field(examples=["1985-03-12"], description="YYYY-MM-DD")
    phone_last4: str = Field(min_length=4, max_length=4, examples=["1001"])


@core.post("/verify")
def verify(body: VerifyIn, request: Request, who=Depends(caller)):
    return store.verify_identity(body.customer_id, body.dob, body.phone_last4, rid(request), who)


@core.get("/customers/{customer_id}")
def customer(customer_id: str):
    return store.get_customer(customer_id)


@core.get("/customers/{customer_id}/accounts")
def accounts(customer_id: str):
    return store.get_accounts(customer_id)


@core.get("/accounts/{account_id}/balance")
def balance(account_id: str, customer_id: str):
    return store.get_balance(account_id, customer_id)


@core.get("/accounts/{account_id}/transactions")
def transactions(account_id: str, customer_id: str, limit: int = 5):
    return store.get_transactions(account_id, customer_id, min(limit, 50))


@core.get("/customers/{customer_id}/cards")
def cards(customer_id: str):
    return store.get_cards(customer_id)


class BlockIn(BaseModel):
    customer_id: str = Field(examples=["C1001"])
    reason: Literal["lost", "stolen", "suspicious_transaction", "customer_request"]


@core.post("/cards/{card_id}/block")
def block_card(card_id: str, body: BlockIn, request: Request, response: Response,
               idem_key: str = IdemKey, who=Depends(caller)):
    payload = {"card_id": card_id, **body.model_dump()}
    code, out, replayed = store.run_idempotent(
        idem_key, "block_card", payload,
        store.block_card_action(card_id, body.customer_id, body.reason, rid(request), who))
    return idem_reply(response, code, out, replayed)


class RefundIn(BaseModel):
    customer_id: str = Field(examples=["C1002"])
    amount: float = Field(gt=0, examples=[25.0])
    reason: str = Field(min_length=3, max_length=60, examples=["Minimum balance fee goodwill"])


@core.post("/accounts/{account_id}/refund", status_code=201)
def refund_fee(account_id: str, body: RefundIn, request: Request, response: Response,
               idem_key: str = IdemKey, who=Depends(caller)):
    payload = {"account_id": account_id, **body.model_dump()}
    code, out, replayed = store.run_idempotent(
        idem_key, "refund_fee", payload,
        store.refund_fee_action(account_id, body.customer_id, body.amount, body.reason, rid(request), who))
    return idem_reply(response, code, out, replayed)


# =====================  CRM / TICKETS  =====================
crm = APIRouter(prefix="/crm", tags=["crm"], dependencies=[Depends(caller)])


class TicketIn(BaseModel):
    customer_id: str = Field(examples=["C1001"])
    category: Literal["complaint", "dispute", "card", "account", "general"]
    priority: Literal["low", "medium", "high", "urgent"] = "medium"
    subject: str = Field(min_length=3, max_length=120, examples=["Unknown transaction on my card"])
    description: str = Field(min_length=3, max_length=2000)


@crm.post("/tickets", status_code=201)
def create_ticket(body: TicketIn, request: Request, response: Response,
                  idem_key: str = IdemKey, who=Depends(caller)):
    code, out, replayed = store.run_idempotent(
        idem_key, "create_ticket", body.model_dump(),
        store.create_ticket_action(**body.model_dump(), request_id=rid(request), actor=who))
    return idem_reply(response, code, out, replayed)


@crm.get("/tickets/{ticket_id}")
def ticket(ticket_id: str):
    return store.get_ticket(ticket_id)


@crm.get("/customers/{customer_id}/tickets")
def tickets(customer_id: str):
    return store.list_tickets(customer_id)


class StatusIn(BaseModel):
    status: Literal["open", "in_progress", "resolved", "closed"]


@crm.patch("/tickets/{ticket_id}")
def update_ticket(ticket_id: str, body: StatusIn, request: Request, who=Depends(caller)):
    return store.update_ticket_status(ticket_id, body.status, rid(request), who)


# =====================  NOTIFICATIONS  =====================
notify = APIRouter(prefix="/notify", tags=["notifications"], dependencies=[Depends(caller)])


class NotifyIn(BaseModel):
    customer_id: str = Field(examples=["C1001"])
    channel: Literal["sms", "email"] = "sms"
    template: Literal["card_blocked", "ticket_created", "ticket_update", "refund_approved", "refund_rejected"]
    params: dict = Field(default_factory=dict, examples=[{"ticket_id": "TKT-0002"}])


@notify.post("/send", status_code=201)
def send(body: NotifyIn, request: Request, response: Response,
         idem_key: str = IdemKey, who=Depends(caller)):
    code, out, replayed = store.run_idempotent(
        idem_key, "send_notification", body.model_dump(),
        store.send_notification_action(body.customer_id, body.channel, body.template, body.params,
                                       rid(request), who))
    return idem_reply(response, code, out, replayed)


@notify.get("/customers/{customer_id}")
def notifications(customer_id: str):
    return store.list_notifications(customer_id)


app.include_router(core)
app.include_router(crm)
app.include_router(notify)

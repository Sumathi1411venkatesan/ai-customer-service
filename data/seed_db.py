"""Step 1: create the fictional Horizon Bank database (SQLite).

All names, numbers and phones are made up. Run:  python data/seed_db.py
"""
import os
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

DATA_DIR = Path(os.getenv("DATA_DIR", Path(__file__).resolve().parent))   # a volume in containers (Step 10)
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "bank.db"
PLATFORM_DB = DATA_DIR / "platform.db"   # approvals, cases, guardrail events, telemetry

SCHEMA = """
CREATE TABLE customers (
    customer_id TEXT PRIMARY KEY, full_name TEXT, dob TEXT, phone TEXT, email TEXT,
    segment TEXT, preferred_language TEXT, failed_verifications INTEGER DEFAULT 0
);
CREATE TABLE accounts (
    account_id TEXT PRIMARY KEY, customer_id TEXT, type TEXT, currency TEXT,
    balance REAL, status TEXT
);
CREATE TABLE cards (
    card_id TEXT PRIMARY KEY, customer_id TEXT, account_id TEXT, type TEXT,
    last4 TEXT, status TEXT, blocked_reason TEXT, updated_at TEXT
);
CREATE TABLE transactions (
    txn_id TEXT PRIMARY KEY, account_id TEXT, ts TEXT, description TEXT,
    amount REAL, channel TEXT
);
CREATE TABLE tickets (
    ticket_id TEXT PRIMARY KEY, customer_id TEXT, category TEXT, priority TEXT,
    subject TEXT, description TEXT, status TEXT, created_at TEXT, updated_at TEXT
);
CREATE TABLE notifications (
    notification_id TEXT PRIMARY KEY, customer_id TEXT, channel TEXT,
    template TEXT, message TEXT, status TEXT, created_at TEXT
);
CREATE TABLE idempotency_keys (
    idem_key TEXT, endpoint TEXT, request_hash TEXT, status_code INTEGER,
    response_json TEXT, created_at TEXT, PRIMARY KEY (idem_key, endpoint)
);
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, request_id TEXT, actor TEXT,
    action TEXT, target TEXT, details TEXT
);
"""

CUSTOMERS = [
    # id, name, dob, phone, email, segment, language
    ("C1001", "Ravi Kumar", "1985-03-12", "+971500001001", "ravi.kumar@example.com", "Premier", "en"),
    ("C1002", "Meena Sundar", "1990-07-25", "+971500001002", "meena.s@example.com", "Retail", "en"),
    ("C1003", "Omar Haddad", "1978-11-02", "+971500001003", "omar.h@example.com", "Retail", "ar"),
    ("C1004", "Fatima Noor", "1995-01-30", "+971500001004", "fatima.n@example.com", "Premier", "ar"),
    ("C1005", "John Mathew", "1982-09-18", "+971500001005", "john.m@example.com", "Retail", "en"),
]

MERCHANTS = ["Carrefour", "ENOC Fuel", "Talabat", "DEWA Bill", "Noon.com", "Salary Credit",
             "ATM Withdrawal", "Etisalat Bill", "Starbucks", "Transfer to Savings"]


def main():
    # Always rebuild from scratch, so every run is repeatable. Tables are dropped instead of deleting
    # the file, so this also works while the bank service is running (Windows locks open files).
    for db in (DB_PATH, PLATFORM_DB):
        if db.exists():
            c = sqlite3.connect(db)
            for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='sqlite_sequence'"
                                  ).fetchall():
                c.execute(f"DROP TABLE {t}")
            c.commit()
            c.close()
    random.seed(42)
    con = sqlite3.connect(DB_PATH)
    con.executescript(SCHEMA)
    now = datetime(2026, 12, 13, 10, 0)

    for i, c in enumerate(CUSTOMERS):
        con.execute("INSERT INTO customers VALUES (?,?,?,?,?,?,?,0)", c)
        cid = c[0]
        n = 1001 + i
        acc_cur, acc_sav = f"A{n}01", f"A{n}02"
        con.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?)",
                    (acc_cur, cid, "Current", "AED", round(random.uniform(3000, 90000), 2), "active"))
        con.execute("INSERT INTO accounts VALUES (?,?,?,?,?,?)",
                    (acc_sav, cid, "Savings", "AED", round(random.uniform(10000, 250000), 2), "active"))
        con.execute("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?)",
                    (f"K{n}1", cid, acc_cur, "Debit", f"{4100 + i}", "active", None, now.isoformat()))
        con.execute("INSERT INTO cards VALUES (?,?,?,?,?,?,?,?)",
                    (f"K{n}2", cid, acc_cur, "Credit", f"{5200 + i}", "active", None, now.isoformat()))

        for t in range(15):
            ts = now - timedelta(days=random.randint(0, 30), hours=random.randint(0, 23))
            m = random.choice(MERCHANTS)
            amt = round(random.uniform(20, 900), 2)
            amt = amt * 20 if m == "Salary Credit" else -amt
            con.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?)",
                        (f"T{n}{t:03d}", acc_cur, ts.isoformat(), m, amt,
                         random.choice(["card", "online", "branch", "transfer"])))

    # One suspicious transaction for the dispute / card-block demo later
    con.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?)",
                ("T1001999", "A100101", (now - timedelta(hours=3)).isoformat(),
                 "ONLINE PURCHASE - UNKNOWN MERCHANT XJ-77", -4999.00, "online"))

    # Bank fees, for the fee refund demo (Step 5)
    con.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?)",
                ("T1002998", "A100201", (now - timedelta(days=2)).isoformat(), "MINIMUM BALANCE FEE", -25.00, "fee"))
    con.execute("INSERT INTO transactions VALUES (?,?,?,?,?,?)",
                ("T1001998", "A100101", (now - timedelta(days=5)).isoformat(), "PAPER STATEMENT FEE", -10.00, "fee"))

    # One existing ticket, so "what is the status of my complaint?" works
    con.execute("INSERT INTO tickets VALUES (?,?,?,?,?,?,?,?,?)",
                ("TKT-0001", "C1002", "complaint", "medium", "ATM did not dispense cash",
                 "ATM at Mall branch debited AED 500 but no cash given.", "in_progress",
                 (now - timedelta(days=2)).isoformat(), (now - timedelta(days=1)).isoformat()))

    con.commit()
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ["customers", "accounts", "cards", "transactions", "tickets"]}
    con.close()
    print(f"Created {DB_PATH}")
    print(counts)


if __name__ == "__main__":
    main()

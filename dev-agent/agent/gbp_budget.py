"""Conservative combined GBP API reservation ledger (offline, no API dispatch).

Uses a shared persistent SQLite database for both providers. The caller must
supply an independently approved conservative USD-to-GBP conversion rate.
This module does not verify provider billing or authorise unattended dispatch.
"""
from datetime import datetime, timezone
from decimal import Decimal
import sqlite3


class GBPBudget:
    def __init__(self, path):
        if not path or path == ":memory:":
            raise ValueError("Persistent database path required")
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("""CREATE TABLE IF NOT EXISTS gbp_reservations (
            request_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            day_utc TEXT NOT NULL,
            reserved_gbp TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('reserved','settled')),
            actual_gbp TEXT
        )""")

    def reserve(self, request_id, provider, maximum_usd, gbp_per_usd,
                now, *, daily_cap_gbp=Decimal("5.00")):
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise ValueError("Invalid request ID")
        if provider not in ("openai", "anthropic"):
            raise ValueError("Unapproved provider")
        for amount in (maximum_usd, gbp_per_usd, daily_cap_gbp):
            if not isinstance(amount, Decimal) or not amount.is_finite() or amount <= 0:
                raise ValueError("Invalid conversion or budget")
        if daily_cap_gbp != Decimal("5.00"):
            raise ValueError("Daily cap must be GBP 5")
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Timezone-aware clock required")
        reserved = maximum_usd * gbp_per_usd
        day = now.astimezone(timezone.utc).date().isoformat()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute(
                "SELECT 1 FROM gbp_reservations WHERE request_id=?", (request_id,)
            ).fetchone():
                self.db.execute("COMMIT")
                return False
            rows = self.db.execute(
                "SELECT reserved_gbp,actual_gbp FROM gbp_reservations WHERE day_utc=?",
                (day,)
            ).fetchall()
            used = sum((Decimal(actual if actual is not None else held)
                        for held, actual in rows), Decimal("0"))
            if used + reserved > daily_cap_gbp:
                raise ValueError("Daily GBP API budget exhausted")
            self.db.execute(
                "INSERT INTO gbp_reservations VALUES (?,?,?,?,?,?)",
                (request_id, provider, day, str(reserved), "reserved", None)
            )
            self.db.execute("COMMIT")
            return True
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def reserve_correction_pair(self, *, provider_job, child_job, request_sha256,
                                receipt_sha256, context_sha256, openai_usd,
                                claude_usd, gbp_per_usd, now):
        """Atomic pair plus permanent receipt claim in the authoritative ledger.

        No provider grant is issued. A committed claim is never retried or
        automatically released, even if the caller crashes after commit.
        """
        import re
        if (not isinstance(provider_job,str) or not re.fullmatch(r"swayzprovider[0-9]{8}c[a-f0-9]{24}",provider_job)
                or not isinstance(child_job,str) or not re.fullmatch(r"slack-[a-f0-9]{24}",child_job)
                or provider_job[-24:]!=child_job[-24:]
                or any(not isinstance(v,str) or not re.fullmatch(r"[a-f0-9]{64}",v)
                       for v in (request_sha256,receipt_sha256,context_sha256))):
            raise ValueError("Invalid correction reservation identity")
        for amount in (openai_usd,claude_usd,gbp_per_usd):
            if not isinstance(amount,Decimal) or not amount.is_finite() or amount<=0:
                raise ValueError("Invalid reservation or conversion")
        if openai_usd+claude_usd>Decimal("0.05"):
            raise PermissionError("Correction USD ceiling exceeded")
        if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Timezone-aware clock required")
        day=now.astimezone(timezone.utc).date().isoformat()
        ids=(provider_job+"-openai",provider_job+"-anthropic")
        amounts=(openai_usd*gbp_per_usd,claude_usd*gbp_per_usd)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("""CREATE TABLE IF NOT EXISTS correction_budget_claims(
              child_job TEXT PRIMARY KEY,provider_job TEXT NOT NULL UNIQUE,
              request_sha256 TEXT NOT NULL UNIQUE,receipt_sha256 TEXT NOT NULL UNIQUE,
              context_sha256 TEXT NOT NULL,day_utc TEXT NOT NULL,
              openai_request_id TEXT NOT NULL UNIQUE,claude_request_id TEXT NOT NULL UNIQUE,
              reserved_usd TEXT NOT NULL,reserved_gbp TEXT NOT NULL)""")
            if self.db.execute("SELECT 1 FROM correction_budget_claims WHERE child_job=? OR provider_job=? OR request_sha256=? OR receipt_sha256=?",
                               (child_job,provider_job,request_sha256,receipt_sha256)).fetchone():
                raise PermissionError("Correction approval already consumed")
            if self.db.execute("SELECT 1 FROM gbp_reservations WHERE request_id IN (?,?)",ids).fetchone():
                raise PermissionError("Provider reservation already exists")
            used=Decimal("0")
            for held,status,actual in self.db.execute("SELECT reserved_gbp,status,actual_gbp FROM gbp_reservations WHERE day_utc=?",(day,)):
                reserved=Decimal(held)
                cost=reserved if actual is None else Decimal(actual)
                if (not reserved.is_finite() or reserved<=0 or not cost.is_finite()
                        or cost<0 or cost>reserved or
                        (status,actual is None) not in (("reserved",True),("settled",False))):
                    raise PermissionError("Malformed authoritative budget record")
                used+=cost
            if used+sum(amounts)>Decimal("5.00"):
                raise PermissionError("Shared daily GBP budget exhausted")
            self.db.execute("INSERT INTO correction_budget_claims VALUES(?,?,?,?,?,?,?,?,?,?)",
                (child_job,provider_job,request_sha256,receipt_sha256,context_sha256,day,*ids,
                 str(openai_usd+claude_usd),str(sum(amounts))))
            for request_id,provider,amount in zip(ids,("openai","anthropic"),amounts):
                self.db.execute("INSERT INTO gbp_reservations VALUES(?,?,?,?,?,?)",
                                (request_id,provider,day,str(amount),"reserved",None))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return {"state":"reserved_no_grant","child_job":child_job,"provider_job":provider_job,
                "request_ids":list(ids),"reserved_usd":str(openai_usd+claude_usd),
                "reserved_gbp":str(sum(amounts)),"execution_authorised":False,"provider_calls":0}

    def settle(self, request_id, actual_gbp):
        if not isinstance(actual_gbp, Decimal) or not actual_gbp.is_finite() or actual_gbp < 0:
            raise ValueError("Invalid actual cost")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = self.db.execute(
                "SELECT reserved_gbp,status FROM gbp_reservations WHERE request_id=?",
                (request_id,)
            ).fetchone()
            if row is None or row[1] != "reserved":
                raise ValueError("Unknown or already settled request")
            if actual_gbp > Decimal(row[0]):
                raise ValueError("Actual cost exceeds reservation; halt dispatch")
            self.db.execute(
                "UPDATE gbp_reservations SET status='settled',actual_gbp=? WHERE request_id=?",
                (str(actual_gbp), request_id)
            )
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def reconcile_correction_pair(self, *, child_job, receipt_sha256, costs, evidence_sha256):
        """Atomic accounting after independent billing verification by root.
        
        Never infer costs from worker output. Permanent claims remain spent.
        The caller must authenticate the external billing evidence first.
        """
        import re
        if (not isinstance(child_job,str) or not re.fullmatch(r"slack-[a-f0-9]{24}",child_job)
                or any(not isinstance(v,str) or not re.fullmatch(r"[a-f0-9]{64}",v)
                       for v in (receipt_sha256,evidence_sha256))
                or not isinstance(costs,dict) or set(costs)!={"openai","anthropic"}
                or any(not isinstance(v,Decimal) or not v.is_finite() or v<0 for v in costs.values())):
            raise ValueError("Exact paired billing evidence required")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            claim=self.db.execute("""SELECT receipt_sha256,openai_request_id,claude_request_id
                FROM correction_budget_claims WHERE child_job=?""",(child_job,)).fetchone()
            if claim is None or claim[0]!=receipt_sha256:
                raise PermissionError("Billing claim mismatch")
            self.db.execute("""CREATE TABLE IF NOT EXISTS correction_billing_reconciliation(
                child_job TEXT PRIMARY KEY,evidence_sha256 TEXT NOT NULL UNIQUE,
                openai_gbp TEXT NOT NULL,anthropic_gbp TEXT NOT NULL)""")
            values=(child_job,evidence_sha256,str(costs["openai"]),str(costs["anthropic"]))
            previous=self.db.execute("SELECT * FROM correction_billing_reconciliation WHERE child_job=?",(child_job,)).fetchone()
            if previous is not None and previous!=values:
                raise PermissionError("Conflicting billing reconciliation")
            for provider,request_id in zip(("openai","anthropic"),claim[1:]):
                row=self.db.execute("SELECT provider,reserved_gbp,status,actual_gbp FROM gbp_reservations WHERE request_id=?",(request_id,)).fetchone()
                if row is None or row[0]!=provider or not Decimal(row[1]).is_finite() or not 0<=costs[provider]<=Decimal(row[1]):
                    raise PermissionError("Billing outside reservation; retain holds")
                if previous is not None:
                    if row[2]!="settled" or Decimal(row[3])!=costs[provider]:
                        raise PermissionError("Settled billing mismatch")
                else:
                    if row[2:]!=("reserved",None):
                        raise PermissionError("Partial settlement requires manual reconciliation")
                    self.db.execute("UPDATE gbp_reservations SET status='settled',actual_gbp=? WHERE request_id=?",
                                    (str(costs[provider]),request_id))
            if previous is None:
                self.db.execute("INSERT INTO correction_billing_reconciliation VALUES(?,?,?,?)",values)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return {"state":"paired_billing_reconciled","child_job":child_job,
                "evidence_sha256":evidence_sha256,"claim_reusable":False}

    def close(self):
        self.db.close()

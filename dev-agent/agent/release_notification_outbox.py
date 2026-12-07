"""Persistent notification outbox; transport supplied by trusted caller.

Only verified review or signed host status messages enter the outbox.
A crash after claiming delivery is ambiguous and never automatically retried.
"""
import sqlite3
from .release_authority import digest,verify_signed,RELEASE_DOMAIN
from .release_notifications import review_message
from .release_status_reporting import status_message

class NotificationOutbox:
    def __init__(self,path,*,channel):
        import re
        if not path or str(path)==":memory:" or not isinstance(channel,str) or not re.fullmatch(r"[CG][A-Z0-9]{2,31}",channel):
            raise PermissionError("Persistent outbox and pinned channel required")
        self.channel=channel
        self.db=sqlite3.connect(path,isolation_level=None,timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_notifications(
            id TEXT PRIMARY KEY, channel TEXT NOT NULL, message TEXT NOT NULL,
            expires INTEGER NOT NULL, state TEXT NOT NULL)""")

    def _queue(self,identity,message,expires):
        ident=digest({"channel":self.channel,"identity":identity})
        self.db.execute("INSERT OR IGNORE INTO arm_notifications VALUES(?,?,?,?,'pending')",
                        (ident,self.channel,message,expires))
        return ident

    def queue_review(self,request,release,*,release_key,now):
        r=verify_signed(release,release_key,RELEASE_DOMAIN)
        if (digest(r)!=request["release_sha256"] or not r["issued_at"]<=now<r["expires_at"]
                or any(r[k]!=request[k] for k in ("commit","previous_commit","target","artifact_sha256","ci_run_id","expires_at"))):
            raise PermissionError("Unverified review notification")
        return self._queue({"review":request["request_sha256"]},review_message(request),r["expires_at"])

    def queue_status(self,envelope,**policy):
        message=status_message(envelope,**policy)
        d=envelope["document"]
        # Deduplicate repeated observations of the same state and release.
        return self._queue({"release":d["release_sha256"],"host":d["host"],"state":d["state"]},
                           message,d["timestamp"]+120)

    def deliver_one(self,send,*,now):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("UPDATE arm_notifications SET state='expired' WHERE state='pending' AND expires<=?",(now,))
            row=self.db.execute("SELECT id,message FROM arm_notifications WHERE channel=? AND state='pending' ORDER BY rowid LIMIT 1",(self.channel,)).fetchone()
            if row:
                self.db.execute("UPDATE arm_notifications SET state='sending' WHERE id=?",(row[0],))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        if not row:
            return None
        try:
            delivered=send(self.channel,row[1]) is True
        except Exception:
            delivered=False
        state="sent" if delivered else "delivery_unconfirmed"
        self.db.execute("UPDATE arm_notifications SET state=? WHERE id=? AND state='sending'",(state,row[0]))
        return {"id":row[0],"state":state}

    def close(self):
        self.db.close()

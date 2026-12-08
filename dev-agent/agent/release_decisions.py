"""Release review ledger. Slack decisions are NOT ARM1 owner signatures.

Only a trusted Slack ingress may supply an authenticated decision receipt.
This module holds no release or owner private signing keys and cannot install.
"""
import hashlib
import hmac
import json
import re
import sqlite3
from .release_authority import canonical,digest,verify_signed,RELEASE_DOMAIN,REPOSITORY,SHA,DIGEST

DOMAIN=b"SWAYZ-ARM-SLACK-DECISION-V1\0"
HOSTS={"droplet-1":"slack-bridge","droplet-2":"development-agent"}

class ReleaseDecisions:
    def __init__(self,path):
        if not path or str(path)==":memory:":
            raise ValueError("Durable decision ledger required")
        self.db=sqlite3.connect(path,isolation_level=None,timeout=5)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS arm_requests(
          request_sha256 TEXT PRIMARY KEY, document BLOB NOT NULL,
          release_envelope BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS arm_decisions(
          request_sha256 TEXT PRIMARY KEY REFERENCES arm_requests(request_sha256),
          nonce TEXT NOT NULL UNIQUE,event_id TEXT NOT NULL UNIQUE,
          receipt BLOB NOT NULL,signature TEXT NOT NULL);
        """)

    def register(self,release,*,release_key,host,now):
        r=verify_signed(release,release_key,RELEASE_DOMAIN)
        if (set(r)!={"version","repository","commit","previous_commit","target","artifact_sha256",
                     "artifact_bytes","ci_run_id","issued_at","expires_at"}
                or type(now) is not int or type(r["version"]) is not int or r["version"]!=1
                or r["repository"]!=REPOSITORY or HOSTS.get(host)!=r["target"]
                or any(not isinstance(r[k],str) or not SHA.fullmatch(r[k]) for k in ("commit","previous_commit"))
                or r["commit"]==r["previous_commit"]
                or not isinstance(r["artifact_sha256"],str) or not DIGEST.fullmatch(r["artifact_sha256"])
                or type(r["artifact_bytes"]) is not int or not 1<=r["artifact_bytes"]<=64*1024*1024
                or type(r["ci_run_id"]) is not int or r["ci_run_id"]<=0
                or any(type(r[k]) is not int for k in ("issued_at","expires_at"))
                or not r["issued_at"]<=now<r["expires_at"]
                or not 0<r["expires_at"]-r["issued_at"]<=86400):
            raise PermissionError("Release review outside policy")
        doc={"host":host,"target":r["target"],"commit":r["commit"],
             "previous_commit":r["previous_commit"],"release_sha256":digest(r),
             "artifact_sha256":r["artifact_sha256"],"ci_run_id":r["ci_run_id"],
             "expires_at":r["expires_at"],"execution_authorised":False}
        request=digest(doc)
        self.db.execute("INSERT OR IGNORE INTO arm_requests VALUES(?,?,?)",
                        (request,canonical(doc),canonical(release)))
        return {"request_sha256":request,**doc,"state":"awaiting_owner_decision"}

    def decide(self,raw,signature,*,key,owner,channel,now):
        if (not isinstance(key,bytes) or len(key)<32 or not isinstance(raw,bytes)
                or len(raw)>2048 or not isinstance(signature,str) or not DIGEST.fullmatch(signature)):
            raise ValueError("Invalid decision receipt")
        if not hmac.compare_digest(hmac.new(key,DOMAIN+raw,hashlib.sha256).hexdigest(),signature):
            raise PermissionError("Untrusted decision ingress")
        d=json.loads(raw)
        fields={"request_sha256","decision","owner","channel","event_ts","nonce","timestamp"}
        if not isinstance(d,dict) or set(d)!=fields or canonical(d)!=raw:
            raise ValueError("Invalid decision schema")
        if (any(not isinstance(d[k],str) for k in fields-{"timestamp"})
                or not DIGEST.fullmatch(d["request_sha256"])
                or d["decision"] not in ("approve","reject")
                or not re.fullmatch(r"[UW][A-Z0-9]{2,31}",d["owner"])
                or not re.fullmatch(r"[CG][A-Z0-9]{2,31}",d["channel"])
                or (d["owner"],d["channel"])!=(owner,channel)
                or not re.fullmatch(r"[0-9]{1,15}\.[0-9]{1,9}",d["event_ts"])
                or not re.fullmatch(r"[a-f0-9]{32,64}",d["nonce"])
                or type(now) is not int or type(d["timestamp"]) is not int):
            raise PermissionError("Invalid owner decision")
        event=int(d["event_ts"].split(".")[0])
        if not 0<=now-d["timestamp"]<=60 or not 0<=d["timestamp"]-event<=60:
            raise PermissionError("Stale decision")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self.db.execute("SELECT document FROM arm_requests WHERE request_sha256=?",
                                (d["request_sha256"],)).fetchone()
            if row is None:
                raise PermissionError("Unknown release review")
            doc=json.loads(row[0])
            if digest(doc)!=d["request_sha256"] or now>=doc["expires_at"]:
                raise PermissionError("Expired or corrupted review")
            self.db.execute("INSERT INTO arm_decisions VALUES(?,?,?,?,?)",
                (d["request_sha256"],d["nonce"],channel+":"+d["event_ts"],raw,signature))
            self.db.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            self.db.execute("ROLLBACK")
            raise PermissionError("Decision already recorded or replayed") from exc
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return {"request_sha256":d["request_sha256"],
                "state":"approved_pending_independent_signature" if d["decision"]=="approve" else "rejected",
                "execution_authorised":False}

    def close(self):
        self.db.close()

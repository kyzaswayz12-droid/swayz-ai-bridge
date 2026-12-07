"""Offline release admission only. No retrieval, installation or root execution.

Two independently provisioned Ed25519 authorities: release reviewer and owner.
The deployment runner has neither private key. An approval is not a shell command.
"""
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

REPOSITORY="kyzaswayz12-droid/swayz-ai-bridge"
SHA=re.compile(r"[a-f0-9]{40}")
DIGEST=re.compile(r"[a-f0-9]{64}")
RELEASE_DOMAIN=b"SWAYZ-ARM-RELEASE-V1\0"
APPROVAL_DOMAIN=b"SWAYZ-ARM-APPROVAL-V1\0"
TARGETS=frozenset({"development-agent","slack-bridge"})


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def verify_signed(envelope,key,domain):
    if not isinstance(key,Ed25519PublicKey):
        raise PermissionError("Pinned public key required")
    if not isinstance(envelope,dict) or set(envelope)!={"document","signature"}:
        raise ValueError("Invalid signed envelope")
    document=envelope["document"]
    signature=envelope["signature"]
    if not isinstance(document,dict) or not isinstance(signature,str) or not re.fullmatch(r"[a-f0-9]{128}",signature):
        raise ValueError("Invalid signature schema")
    raw=canonical(document)
    if len(raw)>16384:
        raise ValueError("Oversized signed document")
    from cryptography.exceptions import InvalidSignature
    try:
        key.verify(bytes.fromhex(signature),domain+raw)
    except InvalidSignature as exc:
        raise PermissionError("Untrusted release authority") from exc
    return document


def verify_admission(release,approval,*,release_key,owner_key,now,expected_host,target,current_commit):
    if not all(isinstance(k,Ed25519PublicKey) for k in (release_key,owner_key)):
        raise PermissionError("Separate pinned authorities required")
    if release_key.public_bytes(Encoding.Raw,PublicFormat.Raw)==owner_key.public_bytes(Encoding.Raw,PublicFormat.Raw):
        raise PermissionError("Release and owner authorities must differ")
    if not isinstance(now,datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Aware clock required")
    current=int(now.astimezone(timezone.utc).timestamp())
    r=verify_signed(release,release_key,RELEASE_DOMAIN)
    a=verify_signed(approval,owner_key,APPROVAL_DOMAIN)
    if set(r)!={"version","repository","commit","previous_commit","target","artifact_sha256",
                "artifact_bytes","ci_run_id","issued_at","expires_at"}:
        raise ValueError("Invalid release schema")
    if (type(r["version"]) is not int or r["version"]!=1 or r["repository"]!=REPOSITORY
            or not isinstance(target,str) or target not in TARGETS or r["target"]!=target
            or any(not isinstance(r[k],str) or not SHA.fullmatch(r[k]) for k in ("commit","previous_commit"))
            or r["previous_commit"]!=current_commit or r["commit"]==current_commit
            or not isinstance(r["artifact_sha256"],str) or not DIGEST.fullmatch(r["artifact_sha256"])
            or type(r["artifact_bytes"]) is not int or not 1<=r["artifact_bytes"]<=64*1024*1024
            or type(r["ci_run_id"]) is not int or r["ci_run_id"]<=0
            or any(type(r[k]) is not int for k in ("issued_at","expires_at"))
            or not r["issued_at"]<=current<=r["expires_at"]
            or not 0<r["expires_at"]-r["issued_at"]<=86400):
        raise PermissionError("Release outside pinned policy")
    if set(a)!={"version","release_sha256","host","target","nonce","issued_at","expires_at","action"}:
        raise ValueError("Invalid owner approval schema")
    if (type(a["version"]) is not int or a["version"]!=1 or a["action"]!="install_once"
            or not isinstance(expected_host,str) or not re.fullmatch(r"[a-z0-9-]{1,64}",expected_host)
            or a["host"]!=expected_host or a["target"]!=target
            or a["release_sha256"]!=digest(r)
            or not isinstance(a["nonce"],str) or not re.fullmatch(r"[a-f0-9]{32,64}",a["nonce"])
            or any(type(a[k]) is not int for k in ("issued_at","expires_at"))
            or not r["issued_at"]<=a["issued_at"]<=current<=a["expires_at"]<=r["expires_at"]
            or not 0<a["expires_at"]-a["issued_at"]<=900):
        raise PermissionError("Owner approval outside exact release scope")
    return {"release_sha256":digest(r),"approval_sha256":digest(a),"nonce":a["nonce"],
            "host":expected_host,"target":target,"commit":r["commit"],"previous_commit":current_commit,
            "artifact_sha256":r["artifact_sha256"],"artifact_bytes":r["artifact_bytes"],
            "ci_run_id":r["ci_run_id"],"expires_at":a["expires_at"],
            "state":"verified_not_installed","execution_authorised":False}


class ReleaseAdmission:
    """Durable admission claim; an interrupted attempt is never replayed."""
    def __init__(self,path):
        if not path or str(path)==":memory:":
            raise ValueError("Persistent ledger required")
        self.db=sqlite3.connect(path,isolation_level=None,timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS release_claims(
            nonce TEXT PRIMARY KEY, approval_sha256 TEXT NOT NULL UNIQUE,
            host TEXT NOT NULL, target TEXT NOT NULL, release_sha256 TEXT NOT NULL,
            document TEXT NOT NULL, UNIQUE(host,target,release_sha256))""")

    def claim(self,release,approval,**policy):
        verified=verify_admission(release,approval,**policy)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO release_claims VALUES(?,?,?,?,?,?)",
                (verified["nonce"],verified["approval_sha256"],verified["host"],verified["target"],
                 verified["release_sha256"],canonical(verified).decode("ascii")))
            self.db.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            self.db.execute("ROLLBACK")
            raise PermissionError("Release approval already consumed") from exc
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return verified

    def close(self):
        self.db.close()

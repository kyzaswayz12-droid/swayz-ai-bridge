"""Offline initial enrolment contract. No public enrolment endpoint.

An independent operator must deliver the random setup secret privately.
Only its hash is persisted. A registered credential cannot be replaced here.
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
from urllib.parse import urlsplit
from .release_passkey import b64
from .release_webauthn import decode

class Enrollment:
    def __init__(self,path,*,origin,rp_id,allow_synced=False):
        url=urlsplit(origin)
        if (not path or str(path)==":memory:" or url.scheme!="https" or url.netloc!=rp_id
                or url.path or url.query or url.fragment or "." not in rp_id
                or type(allow_synced) is not bool):
            raise PermissionError("Pinned HTTPS enrolment policy required")
        self.origin=origin
        self.rp=rp_id
        self.allow_synced=allow_synced
        self.db=sqlite3.connect(path,isolation_level=None,timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_enrollment(
            id INTEGER PRIMARY KEY CHECK(id=1), secret_hash BLOB NOT NULL,
            challenge BLOB, handle BLOB NOT NULL, expires INTEGER NOT NULL,
            consumed INTEGER NOT NULL DEFAULT 0)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_owner_credential(
            id INTEGER PRIMARY KEY CHECK(id=1), credential BLOB NOT NULL,
            public_key BLOB NOT NULL, count INTEGER NOT NULL, handle BLOB NOT NULL)""")

    def provision(self,*,now,operator_confirmed=False):
        # This is an offline operator contract, not an authentication mechanism.
        if operator_confirmed is not True or type(now) is not int:
            raise PermissionError("Independent operator provisioning required")
        secret=secrets.token_urlsafe(32)
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM arm_owner_credential").fetchone():
                raise PermissionError("Owner already enrolled")
            self.db.execute("INSERT INTO arm_enrollment VALUES(1,?,NULL,?,?,0)",
                (hashlib.sha256(secret.encode()).digest(),secrets.token_bytes(32),now+600))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return secret

    def _row(self,secret,now):
        if not isinstance(secret,str) or len(secret)>128 or type(now) is not int:
            raise PermissionError("Invalid setup secret")
        row=self.db.execute("SELECT secret_hash,challenge,handle,expires,consumed FROM arm_enrollment WHERE id=1").fetchone()
        if row is None or row[4] or now>=row[3] or not hmac.compare_digest(row[0],hashlib.sha256(secret.encode()).digest()):
            raise PermissionError("Invalid or expired setup")
        return row

    def options(self,secret,*,now):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self._row(secret,now)
            challenge=row[1] or secrets.token_bytes(32)
            self.db.execute("UPDATE arm_enrollment SET challenge=? WHERE id=1",(challenge,))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return {"challenge":b64(challenge),"rp":{"id":self.rp,"name":"Swayz Release Manager"},
                "user":{"id":b64(row[2]),"name":"owner","displayName":"Swayz Owner"},
                "pubKeyCredParams":[{"type":"public-key","alg":-7}],
                "authenticatorSelection":{"residentKey":"required","userVerification":"required"},
                "attestation":"none","timeout":120000}

    def finish(self,secret,credential,*,now):
        from webauthn import verify_registration_response
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self._row(secret,now)
            if row[1] is None:
                raise PermissionError("No issued challenge")
            self.db.execute("UPDATE arm_enrollment SET consumed=1 WHERE id=1")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        client=json.loads(decode(credential["response"]["clientDataJSON"]))
        if client.get("crossOrigin",False) is not False or "topOrigin" in client:
            raise PermissionError("Cross-origin enrolment forbidden")
        result=verify_registration_response(credential=credential,expected_challenge=row[1],
            expected_origin=self.origin,expected_rp_id=self.rp,require_user_verification=True)
        if not self.allow_synced and (result.credential_device_type.value!="single_device" or result.credential_backed_up):
            raise PermissionError("Synced passkeys disabled")
        self.db.execute("INSERT INTO arm_owner_credential VALUES(1,?,?,?,?)",
            (result.credential_id,result.credential_public_key,result.sign_count,row[2]))
        return {"state":"owner_enrolled_not_authorised","execution_authorised":False}

    def close(self):
        self.db.close()

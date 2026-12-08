"""Independent owner authority prototype. No HTTP routes or installation rights.

A reviewed WebAuthn library must supply the verifier. No verification fallback,
no registration from Slack, and no translation to ARM1 Ed25519 signatures.
"""
import secrets
import sqlite3
import json
import base64
from urllib.parse import urlsplit
from .release_authority import canonical,digest,DIGEST
from .release_owner_client import review_package

def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

class PasskeyApprovals:
    def __init__(self,path,*,origin,rp_id,credential_id,public_key,verifier):
        url=urlsplit(origin)
        if (url.scheme!="https" or url.netloc!=rp_id or url.path or url.query or url.fragment
                or not rp_id or "." not in rp_id or not isinstance(credential_id,bytes)
                or not 1<=len(credential_id)<=1024 or not isinstance(public_key,bytes)
                or not 1<=len(public_key)<=4096 or not callable(verifier)
                or not path or str(path)==":memory:"):
            raise PermissionError("Pinned independent owner policy required")
        self.origin=origin
        self.rp_id=rp_id
        self.credential_id=credential_id
        self.public_key=public_key
        self.verifier=verifier
        self.db=sqlite3.connect(path,isolation_level=None,timeout=5)
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_passkey_challenges(
          challenge TEXT PRIMARY KEY, request_sha256 TEXT NOT NULL,
          binding BLOB NOT NULL, expires INTEGER NOT NULL,
          consumed INTEGER NOT NULL DEFAULT 0)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_passkey_results(
          request_sha256 TEXT PRIMARY KEY, evidence BLOB NOT NULL)""")

    def issue(self,package,*,now,**review_policy):
        review=review_package(package,now=now,**review_policy)
        binding={"request_sha256":review["request_sha256"],"release_sha256":review["release_sha256"],
                 "host":review["host"],"target":review["target"],"commit":review["commit"],
                 "previous_commit":review["previous_commit"],"action":"approve_release",
                 "expires":min(now+120,review["approval_expires_at"]),
                 "origin":self.origin,"rp_id":self.rp_id,"credential_id":b64(self.credential_id)}
        challenge=b64(secrets.token_bytes(32))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM arm_passkey_results WHERE request_sha256=?",
                               (binding["request_sha256"],)).fetchone():
                raise PermissionError("Release decision already recorded")
            self.db.execute("UPDATE arm_passkey_challenges SET consumed=1 WHERE request_sha256=?",
                            (binding["request_sha256"],))
            self.db.execute("INSERT INTO arm_passkey_challenges VALUES(?,?,?,?,0)",
                            (challenge,binding["request_sha256"],canonical(binding),binding["expires"]))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return {"challenge":challenge,"rpId":self.rp_id,"timeout":120000,
                "userVerification":"required","allowCredentials":[{"id":b64(self.credential_id),"type":"public-key"}],
                "binding":binding,"execution_authorised":False}

    def accept(self,challenge,assertion,*,expected_request,now):
        if (type(now) is not int or not isinstance(expected_request,str) or not DIGEST.fullmatch(expected_request)
                or not isinstance(challenge,str) or len(challenge)!=43
                or not isinstance(assertion,dict) or len(canonical(assertion))>16384):
            raise PermissionError("Invalid assertion submission")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self.db.execute("SELECT request_sha256,binding,expires,consumed FROM arm_passkey_challenges WHERE challenge=?",
                                (challenge,)).fetchone()
            if row is None or row[0]!=expected_request or row[3]!=0 or now>=row[2]:
                raise PermissionError("Unknown, expired or consumed challenge")
            binding=json.loads(row[1])
            if (binding["request_sha256"]!=expected_request or binding["expires"]!=row[2]
                    or binding["origin"]!=self.origin or binding["rp_id"]!=self.rp_id
                    or binding["credential_id"]!=b64(self.credential_id)
                    or binding["action"]!="approve_release"):
                raise PermissionError("Challenge binding mismatch")
            # Consume before verification; a failed attempt cannot be replayed.
            self.db.execute("UPDATE arm_passkey_challenges SET consumed=1 WHERE challenge=?",(challenge,))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        result=self.verifier(assertion=assertion,expected_challenge=base64.urlsafe_b64decode(challenge+"="),
            expected_origin=self.origin,expected_rp_id=self.rp_id,credential_id=self.credential_id,
            credential_public_key=self.public_key,require_user_verification=True)
        if result is not True:
            raise PermissionError("Passkey assertion not verified")
        evidence={"binding":binding,"challenge":challenge,"assertion_sha256":digest(assertion),
                  "state":"passkey_verified_not_installed","execution_authorised":False}
        try:
            self.db.execute("INSERT INTO arm_passkey_results VALUES(?,?)",
                            (expected_request,canonical(evidence)))
        except sqlite3.IntegrityError as exc:
            raise PermissionError("Release already approved") from exc
        return evidence

    def close(self):
        self.db.close()

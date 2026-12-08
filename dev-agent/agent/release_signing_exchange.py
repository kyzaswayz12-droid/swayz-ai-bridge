"""Portable signing exchange. No private owner key, network or installation."""
import json
import sqlite3
from .release_authority import canonical,digest,APPROVAL_DOMAIN,DIGEST
from .release_owner_handoff import signing_request,verify_handoff

class SigningExchange:
    def __init__(self,store):
        self.store=store
        self.db=store.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS arm_signing_exchange(
          request_sha256 TEXT PRIMARY KEY, package BLOB NOT NULL,
          nonce TEXT NOT NULL UNIQUE, accepted BLOB)""")

    def issue(self,request_sha256,**policy):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self.db.execute("SELECT package,accepted FROM arm_signing_exchange WHERE request_sha256=?",
                                (request_sha256,)).fetchone()
            if row is not None:
                package=json.loads(row[0])
                if row[1] is not None or policy["now"]>=package["document"]["expires_at"]:
                    raise PermissionError("Signing request consumed or expired")
            else:
                package=signing_request(self.store,request_sha256,**policy)
                self.db.execute("INSERT INTO arm_signing_exchange VALUES(?,?,?,NULL)",
                    (request_sha256,canonical(package),package["document"]["nonce"]))
            self.db.execute("COMMIT")
            return package
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def submit(self,request_sha256,signature,**policy):
        if not isinstance(request_sha256,str) or not DIGEST.fullmatch(request_sha256):
            raise PermissionError("Invalid request identity")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row=self.db.execute("SELECT package,accepted FROM arm_signing_exchange WHERE request_sha256=?",
                                (request_sha256,)).fetchone()
            if row is None or row[1] is not None:
                raise PermissionError("Unknown or consumed signing package")
            package=json.loads(row[0])
            if (package["request_sha256"]!=request_sha256 or
                package["signing_bytes_hex"]!=(APPROVAL_DOMAIN+canonical(package["document"])).hex()):
                raise PermissionError("Signing package integrity failure")
            result=verify_handoff(package,signature,**policy)
            self.db.execute("UPDATE arm_signing_exchange SET accepted=? WHERE request_sha256=?",
                            (canonical(result),request_sha256))
            self.db.execute("COMMIT")
            return {"request_sha256":request_sha256,"state":"signature_verified_not_installed",
                    "execution_authorised":False}
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
